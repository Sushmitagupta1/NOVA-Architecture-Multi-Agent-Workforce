from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .llm import LLMClient
from .store import RunStore, new_run_id, utc_now


class Orchestrator:
    def __init__(self, base_dir: Path, mode: str = "auto"):
        self.base_dir = base_dir
        self.settings = self._load_json("config/settings.json")
        self.agents = {a["id"]: a for a in self._load_json("config/agents.json")["agents"]}
        llm = self.settings.get("llm", {})
        requested = mode or self.settings.get("app", {}).get("default_mode", "auto")
        self.llm = LLMClient(
            mode=requested,
            base_url=llm.get("base_url", "http://localhost:11434"),
            model=llm.get("model", "llama3.2"),
            timeout=int(llm.get("timeout_seconds", 120)),
            temperature=float(llm.get("temperature", 0.2)),
        )

    def _load_json(self, rel: str) -> Any:
        return json.loads((self.base_dir / rel).read_text(encoding="utf-8"))

    def _load_text(self, rel: str) -> str:
        return (self.base_dir / rel).read_text(encoding="utf-8")

    def run(self, task_path: Path, workflow_path: Path) -> Path:
        task = json.loads(task_path.read_text(encoding="utf-8"))
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        run_id = new_run_id()
        store = RunStore(self.base_dir / "outputs", run_id)
        store.init()
        store.log("run.config", {"mode_requested": self.llm.requested_mode, "mode_resolved": self.llm.mode, "model": self.llm.model})
        store.log("task.loaded", {"title": task.get("title"), "workflow": workflow.get("id")})
        store.write_json("task.json", task)
        store.write_json("workflow.json", workflow)

        state: dict[str, Any] = {
            "run_id": run_id,
            "status": "planning",
            "mode": self.llm.mode,
            "task_title": task.get("title"),
            "workflow": workflow.get("id"),
            "started_at": utc_now(),
            "completed_at": None,
            "steps": {},
            "artifacts": [],
            "approvals": [],
        }

        # Manager plan (LLM) for auditability
        plan = self._generate_plan(task, workflow, store)
        state["plan"] = plan
        store.write_json("plan.json", plan)

        state["status"] = "running"
        store.write_json("state.json", state)

        context: dict[str, Any] = {"task": task, "workflow": workflow, "results": {}}
        steps = workflow.get("steps", [])
        completed: set[str] = set()

        for _ in range(len(steps) + 5):
            progressed = False
            for step in steps:
                sid = step["id"]
                if sid in completed:
                    continue
                deps = step.get("depends_on", [])
                if not all(d in completed for d in deps):
                    continue
                progressed = True
                self._execute_step(step, task, workflow, context, state, store)
                completed.add(sid)
                store.write_json("state.json", state)
                # Stop on QA fail if configured
                if step.get("agent") == "qa_compliance" and self.settings.get("orchestration", {}).get("stop_on_qa_fail", True):
                    qa = context["results"].get(sid, {}).get("output", {})
                    if isinstance(qa, dict) and qa.get("decision") == "FAIL":
                        store.log("run.blocked", {"reason": "QA FAIL", "step": sid})
                        state["status"] = "awaiting_approval" if any(a.get("status") == "pending" for a in state["approvals"]) else "review"
                        # continue to compile step if exists? no, blocked
                        # but still allow manager compile if it depends on QA and we want package; deps prevent it anyway when failed? we'll mark blocked
                        state["blocked_reason"] = "QA FAIL - remediation required before delivery"
                        # mark remaining non-completed steps as skipped
                        for s in steps:
                            if s["id"] not in completed:
                                state["steps"][s["id"]] = {"status": "skipped", "reason": "Blocked by QA FAIL"}
                        store.write_json("state.json", state)
                        store.log("run.finished", {"status": state["status"]})
                        state["completed_at"] = utc_now()
                        store.write_json("state.json", state)
                        return store.run_dir
            if not progressed:
                break

        # finalize
        pending = [a for a in state["approvals"] if a.get("status") == "pending"]
        if state.get("status") not in ("failed", "cancelled"):
            state["status"] = "awaiting_approval" if pending else "completed"
        state["completed_at"] = utc_now()
        store.write_json("state.json", state)
        store.log("run.finished", {"status": state["status"], "pending_approvals": len(pending)})
        return store.run_dir

    def _generate_plan(self, task: dict[str, Any], workflow: dict[str, Any], store: RunStore) -> dict[str, Any]:
        agent = self.agents["studio_manager"]
        system = self._load_text(agent["prompt"])
        user = (
            "Create an execution plan for this architecture task.\n\n"
            f"TASK_JSON:\n{json.dumps(task, ensure_ascii=False, indent=2)}\n\n"
            f"WORKFLOW_JSON:\n{json.dumps(workflow, ensure_ascii=False, indent=2)}\n"
        )
        store.log("plan.requested", {"agent": agent["id"]})
        raw = self.llm.generate(system, user)
        plan = self._parse_json(raw)
        if not plan:
            plan = {"objective": task.get("title"), "deliverables": task.get("deliverables", []), "constraints": task.get("constraints", []), "assumptions": [], "approval_points": [], "subtasks": workflow.get("steps", []), "raw": raw[:2000]}
        return plan

    def _execute_step(self, step: dict[str, Any], task: dict[str, Any], workflow: dict[str, Any], context: dict[str, Any], state: dict[str, Any], store: RunStore) -> None:
        sid = step["id"]
        agent_id = step["agent"]
        agent = self.agents.get(agent_id)
        if not agent:
            state["steps"][sid] = {"status": "failed", "error": f"Unknown agent: {agent_id}"}
            store.log("step.failed", {"step": sid, "error": "unknown agent"})
            return

        store.log("step.started", {"step": sid, "agent": agent_id, "title": step.get("title")})
        state["steps"][sid] = {"status": "running", "agent": agent_id, "title": step.get("title"), "started_at": utc_now()}

        # Approval gate (recorded; we don't block mock execution but we mark it)
        if step.get("approval_required"):
            approval = {
                "step_id": sid,
                "agent": agent_id,
                "reason": step.get("approval_reason", "Human approval required"),
                "status": "pending",
                "created_at": utc_now(),
            }
            state["approvals"].append(approval)
            store.log("approval.required", approval)

        system = self._load_text(agent["prompt"])
        user = self._build_user_prompt(step, task, workflow, context)
        raw = self.llm.generate(system, user)
        output = self._parse_json(raw)
        if output is None:
            output = {"status": "ok", "summary": raw[:1000], "raw_text": raw[:4000], "warnings": ["Output was not valid JSON; stored as raw text."]}

        # Persist step output
        artifact_name = f"{sid}_{agent_id}.json"
        store.write_artifact(artifact_name, json.dumps(output, indent=2, ensure_ascii=False))
        state["artifacts"].append({"step": sid, "agent": agent_id, "path": f"artifacts/{artifact_name}", "type": "json"})
        context["results"][sid] = {"agent": agent_id, "title": step.get("title"), "output": output}

        # Extra human-readable artifacts for key agents
        self._write_human_artifacts(sid, agent_id, output, task, context, state, store)

        state["steps"][sid].update({"status": "completed", "completed_at": utc_now(), "artifact": f"artifacts/{artifact_name}"})
        store.log("step.completed", {"step": sid, "agent": agent_id})

    def _build_user_prompt(self, step: dict[str, Any], task: dict[str, Any], workflow: dict[str, Any], context: dict[str, Any]) -> str:
        prior = []
        for dep in step.get("depends_on", []):
            if dep in context["results"]:
                prior.append({"step": dep, "agent": context["results"][dep]["agent"], "output": context["results"][dep]["output"]})
        return (
            f"STEP: {step.get('id')} - {step.get('title')}\n"
            f"AGENT: {step.get('agent')}\n\n"
            f"TASK_JSON:\n{json.dumps(task, ensure_ascii=False, indent=2)}\n\n"
            f"WORKFLOW_JSON:\n{json.dumps(workflow, ensure_ascii=False, indent=2)}\n\n"
            f"PRIOR_RESULTS_JSON:\n{json.dumps(prior, ensure_ascii=False, indent=2)}\n\n"
            "Produce the required JSON output for this step. Be specific, evidence-based, and list assumptions."
        )

    def _write_human_artifacts(self, sid: str, agent_id: str, output: dict[str, Any], task: dict[str, Any], context: dict[str, Any], state: dict[str, Any], store: RunStore) -> None:
        if agent_id == "brief_program" and isinstance(output, dict):
            md = self._render_brief(output, task)
            store.write_artifact("project_brief.md", md)
            state["artifacts"].append({"step": sid, "agent": agent_id, "path": "artifacts/project_brief.md", "type": "markdown"})
        if agent_id == "qa_compliance" and isinstance(output, dict):
            md = self._render_qa(output)
            store.write_artifact("qa_report.md", md)
            state["artifacts"].append({"step": sid, "agent": agent_id, "path": "artifacts/qa_report.md", "type": "markdown"})
        if agent_id == "studio_manager" and isinstance(output, dict):
            # compile proposal draft
            md = self._render_proposal(task, context, output)
            store.write_artifact("proposal_draft.md", md)
            state["artifacts"].append({"step": sid, "agent": agent_id, "path": "artifacts/proposal_draft.md", "type": "markdown"})

    def _render_brief(self, output: dict[str, Any], task: dict[str, Any]) -> str:
        b = output.get("project_brief", {})
        rows = []
        for s in output.get("space_program", []) or []:
            rows.append(f"| {s.get('space','')} | {s.get('qty','')} | {s.get('target_area_sqm','')} | {', '.join(s.get('adjacencies',[]))} | {s.get('notes','')} |")
        goals = "\n".join([f"- {g}" for g in b.get("client_goals", [])]) or "- (TBD)"
        constraints = "\n".join([f"- {c}" for c in b.get("constraints", [])]) or "- (TBD)"
        assumptions = "\n".join([f"- {a}" for a in output.get("assumptions", [])]) or "- None stated"
        questions = "\n".join([f"- {q}" for q in output.get("open_questions", [])]) or "- None"
        return (
            f"# Project Brief\n\n"
            f"## Project\n- **Name:** {b.get('project_name', task.get('title',''))}\n- **Type:** {b.get('project_type','')}\n- **Location:** {b.get('location','')}\n- **Client:** {task.get('client','')}\n\n"
            f"## Goals\n{goals}\n\n## Constraints\n{constraints}\n\n## Schedule / Budget\n- **Schedule:** {b.get('schedule','')}\n- **Budget:** {b.get('budget','')}\n\n"
            f"## Space Program\n| Space | Qty | Target Area (sqm) | Adjacencies | Notes |\n|---|---:|---:|---|---|\n" + "\n".join(rows) + "\n\n"
            f"## Assumptions\n{assumptions}\n\n## Open Questions\n{questions}\n"
        )

    def _render_qa(self, output: dict[str, Any]) -> str:
        req_rows = [f"| {r.get('requirement','')} | {r.get('result','')} | {r.get('note','')} |" for r in output.get('requirement_checks', [])]
        issue_rows = [f"| {i.get('severity','')} | {i.get('issue','')} | {i.get('evidence','')} |" for i in output.get('issues', [])]
        steps = "\n".join([f"- {s}" for s in output.get('remediation_steps', [])]) or "- None"
        warnings = "\n".join([f"- {w}" for w in output.get('warnings', [])]) or "- None"
        return (
            f"# QA & Compliance Review\n\n"
            f"- **Decision:** {output.get('decision','')}\n- **Summary:** {output.get('summary','')}\n- **Approval required:** {output.get('approval_required', True)}\n\n"
            f"## Requirement checks\n| Requirement | Result | Note |\n|---|---|---|\n" + "\n".join(req_rows) + "\n\n"
            f"## Issues\n| Severity | Issue | Evidence |\n|---|---|---|\n" + ("\n".join(issue_rows) or "| - | None | - |") + "\n\n"
            f"## Remediation steps\n{steps}\n\n## Warnings / compliance flags\n{warnings}\n\n"
            "> Note: Code/zoning/accessibility/life-safety conclusions require licensed architect and local-authority confirmation.\n"
        )

    def _render_proposal(self, task: dict[str, Any], context: dict[str, Any], manager_output: dict[str, Any]) -> str:
        # pull from prior results if present
        brief = {}
        design = {}
        qa = {}
        for r in context.get("results", {}).values():
            out = r.get("output", {})
            if r.get("agent") == "brief_program":
                brief = out
            if r.get("agent") == "design_assistant":
                design = out
            if r.get("agent") == "qa_compliance":
                qa = out
        b = brief.get("project_brief", {}) if isinstance(brief, dict) else {}
        options = design.get("concept_options", []) if isinstance(design, dict) else []
        opt_lines = []
        for o in options:
            opt_lines.append(f"- **{o.get('name','Option')}**: {o.get('big_idea','')}")
        deliverables = "\n".join([f"- {d}" for d in task.get("deliverables", [])]) or "- TBD"
        assumptions = "\n".join([f"- {a}" for a in (brief.get("assumptions", []) if isinstance(brief, dict) else [])]) or "- TBD"
        next_steps = "\n".join([f"- {s}" for s in (qa.get("remediation_steps", []) if isinstance(qa, dict) else [])]) or "- Architect review and client approval"
        return (
            f"# Proposal (Draft - for architect review)\n\n"
            f"## 1. Understanding of the brief\n"
            f"Project: **{b.get('project_name', task.get('title',''))}** ({b.get('project_type','')}, {b.get('location','')}).\n"
            f"Client goal: { '; '.join(b.get('client_goals', [])[:3]) }\n\n"
            f"## 2. Proposed approach\n"
            f"- Confirm measured survey and constraints.\n- Finalize brief and program.\n- Develop preferred concept into design-development set.\n- Coordinate consultant/compliance inputs before issue.\n\n"
            f"## 3. Concept direction (preliminary)\n" + ("\n".join(opt_lines) or "- To be developed after brief confirmation.") + "\n\n"
            f"## 4. Scope of services (proposed)\n- Concept design\n- Design development (on approval)\n- Documentation support (on approval)\n- Coordination / periodic site visits (as agreed)\n\n"
            f"## 5. Deliverables\n{deliverables}\n\n"
            f"## 6. Assumptions & exclusions\n{assumptions}\n- Statutory approvals/consultant fees excluded unless stated.\n\n"
            f"## 7. Schedule & commercial\n- **Timeline:** {b.get('schedule', 'TBD')}\n- **Fee/Budget note:** {b.get('budget','TBD')} (detailed fee proposal to be confirmed)\n\n"
            f"## 8. Next steps / approval\n{next_steps}\n\n"
            f"---\n_QA decision: {(qa.get('decision') if isinstance(qa, dict) else 'N/A')}. Draft for internal architect review only. Do not send to client without approval._\n"
        )

    def _parse_json(self, text: str) -> dict[str, Any] | None:
        text = (text or "").strip()
        if not text:
            return None
        # try direct parse
        try:
            obj = json.loads(text)
            return obj if isinstance(obj, dict) else {"value": obj}
        except Exception:
            pass
        # try to extract first JSON object
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                obj = json.loads(text[start:end+1])
                return obj if isinstance(obj, dict) else {"value": obj}
            except Exception:
                return None
        return None
