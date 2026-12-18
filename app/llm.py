from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class LLMClient:
    def __init__(self, mode: str, base_url: str, model: str, timeout: int = 120, temperature: float = 0.2):
        self.requested_mode = mode
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.mode = self._resolve_mode(mode)

    def _resolve_mode(self, mode: str) -> str:
        if mode == "mock":
            return "mock"
        if mode == "ollama":
            return "ollama"
        # auto
        try:
            req = urllib.request.Request(self.base_url + "/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status == 200:
                    return "ollama"
        except Exception:
            return "mock"
        return "mock"

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        if self.mode == "ollama":
            return self._ollama_generate(system_prompt, user_prompt)
        return self._mock_generate(system_prompt, user_prompt)

    def _ollama_generate(self, system_prompt: str, user_prompt: str) -> str:
        payload = {
            "model": self.model,
            "system": system_prompt,
            "prompt": user_prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": self.temperature},
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/api/generate",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                return body.get("response", "").strip()
        except urllib.error.URLError as e:
            # fallback to mock if ollama fails mid-run
            return self._mock_generate(system_prompt, user_prompt + f"\n\n[ollama_error:{e}]")

    def _mock_generate(self, system_prompt: str, user_prompt: str) -> str:
        # Deterministic, structured mock outputs keyed by agent prompt name.
        sp = system_prompt.lower()
        task = _extract_task(user_prompt)
        if "studio manager" in sp:
            return json.dumps(_mock_plan(task), ensure_ascii=False)
        if "brief & program agent" in sp:
            return json.dumps(_mock_brief(task), ensure_ascii=False)
        if "research & precedent agent" in sp:
            return json.dumps(_mock_research(task), ensure_ascii=False)
        if "design assistant agent" in sp:
            return json.dumps(_mock_design(task), ensure_ascii=False)
        if "documentation / bim agent" in sp:
            return json.dumps(_mock_bim(task), ensure_ascii=False)
        if "qa & compliance reviewer" in sp:
            return json.dumps(_mock_qa(task, user_prompt), ensure_ascii=False)
        return json.dumps({"status": "ok", "summary": "Mock response", "evidence": [], "warnings": ["No mock template for this agent."]}, ensure_ascii=False)


def _extract_task(user_prompt: str) -> dict[str, Any]:
    # The orchestrator embeds TASK_JSON: {...}
    marker = "TASK_JSON:"
    if marker in user_prompt:
        raw = user_prompt.split(marker, 1)[1].strip()
        # take until next marker if present
        for stop in ["\nCONTEXT_JSON:", "\nWORKFLOW_JSON:"]:
            if stop in raw:
                raw = raw.split(stop, 1)[0].strip()
        try:
            return json.loads(raw)
        except Exception:
            pass
    return {"title": "Architecture task", "description": user_prompt[:500]}


def _mock_plan(task: dict[str, Any]) -> dict[str, Any]:
    title = task.get("title", "Architecture task")
    return {
        "objective": f"Deliver a QA-reviewed proposal package for: {title}",
        "deliverables": task.get("deliverables", ["project brief", "concept options", "QA report", "proposal draft"]),
        "constraints": task.get("constraints", []),
        "assumptions": [
            "Site survey and exact dimensions to be confirmed by architect.",
            "Local codes/zoning to be verified by licensed architect/local authority.",
            "No Revit/AutoCAD write actions will be executed without approval."
        ],
        "approval_points": [
            "Before sending any client-facing proposal.",
            "Before any design/code-compliance sign-off.",
            "Before any Revit/AutoCAD model write action."
        ],
        "subtasks": [
            {"id": "T1", "title": "Build project brief and program", "description": "Extract requirements and produce space program.", "assigned_agent": "brief_program", "depends_on": [], "expected_output": "project_brief.json"},
            {"id": "T2", "title": "Research context and precedents", "description": "Collect context/precedents with cited sources and assumptions.", "assigned_agent": "research_precedent", "depends_on": ["T1"], "expected_output": "research_pack.json"},
            {"id": "T3", "title": "Draft concept options", "description": "Create 2-3 concept options with trade-offs and draft area schedule.", "assigned_agent": "design_assistant", "depends_on": ["T1", "T2"], "expected_output": "concept_options.json"},
            {"id": "T4", "title": "QA review", "description": "Check completeness/evidence and return PASS/FAIL.", "assigned_agent": "qa_compliance", "depends_on": ["T1", "T2", "T3"], "expected_output": "qa_report.json"},
            {"id": "T5", "title": "Compile proposal for approval", "description": "Package deliverables for architect review.", "assigned_agent": "studio_manager", "depends_on": ["T4"], "expected_output": "proposal_draft.md"}
        ]
    }


def _mock_brief(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "ok",
        "summary": f"Structured brief and program prepared for {task.get('project_type', 'project')}.",
        "project_brief": {
            "project_name": task.get("title", "Proposed project"),
            "project_type": task.get("project_type", "Architecture project"),
            "location": task.get("location", "TBD"),
            "client_goals": [
                "Calm, clean, daylight-friendly environment",
                "Efficient patient/staff flow",
                "Durable, low-maintenance finishes",
                "Ready for opening within target timeline"
            ],
            "constraints": task.get("constraints", []),
            "schedule": "Target opening in 4 months (design+fit-out schedule to be confirmed)",
            "budget": "Budget-sensitive (CAPEX limit to be confirmed by client)"
        },
        "space_program": [
            {"space": "Reception / Waiting", "qty": 1, "target_area_sqm": 28, "adjacencies": ["Entry", "Consult rooms", "Pharmacy counter"], "notes": "Daylight, clear wayfinding, accessible seating"},
            {"space": "Consult Room", "qty": 2, "target_area_sqm": 12, "adjacencies": ["Waiting", "Staff area"], "notes": "Privacy acoustic separation"},
            {"space": "Minor Procedure Room", "qty": 1, "target_area_sqm": 14, "adjacencies": ["Consult rooms", "Storage"], "notes": "Easy-clean finishes; clinical services to be confirmed"},
            {"space": "Pharmacy Counter / Dispensary", "qty": 1, "target_area_sqm": 8, "adjacencies": ["Waiting", "Storage"], "notes": "Secure storage; visibility from reception"},
            {"space": "Staff Area / Pantry", "qty": 1, "target_area_sqm": 10, "adjacencies": ["Consult rooms"], "notes": "Staff lockers/handwash as required"},
            {"space": "Accessible Toilet", "qty": 1, "target_area_sqm": 6, "adjacencies": ["Waiting"], "notes": "Barrier-free; confirm local accessibility code"},
            {"space": "Storage / Utility", "qty": 1, "target_area_sqm": 8, "adjacencies": ["Procedure room", "Pharmacy"], "notes": "Clean/soiled separation if required"},
            {"space": "Circulation / Services allowance", "qty": 1, "target_area_sqm": 24, "adjacencies": ["All"], "notes": "Includes corridors/entry/services zone"}
        ],
        "assumptions": [
            "Total area assumed 180 sqm pending measured survey.",
            "Ground-floor shell has feasible service connections (to verify).",
            "Clinical waste and MEP requirements to be confirmed with consultants."
        ],
        "open_questions": [
            "Confirm exact surveyed area and existing structural/service constraints.",
            "What are consulting hours and peak patient load?",
            "Any imaging/lab equipment or special electrical/plumbing needs?",
            "Confirm local accessibility, fire, and healthcare licensing requirements."
        ],
        "evidence": ["Client request (sample_task.json)"],
        "warnings": ["Accessibility/fire/healthcare compliance must be confirmed by licensed architect and local authority."]
    }


def _mock_research(task: dict[str, Any]) -> dict[str, Any]:
    loc = task.get("location", "project location")
    return {
        "status": "ok",
        "summary": f"Context and precedent scan prepared for {loc}. Facts marked for verification where sources are not project-specific.",
        "site_context": [
            {"topic": "Climate", "finding": "Hot-dry/warm-humid seasonal mix; prioritize shading, daylight control, and low-maintenance finishes.", "source": "General climate guidance (verify local climate data for Ahmedabad)", "confidence": "medium"},
            {"topic": "Accessibility", "finding": "Barrier-free entry, accessible toilet, and clear circulation required; confirm applicable local code/standards.", "source": "Project constraint / universal access best practice (requires code verification)", "confidence": "medium"},
            {"topic": "Healthcare fit-out", "finding": "Durable, cleanable surfaces and clear separation of public/clinical/staff flows recommended for small clinics.", "source": "General healthcare planning practice (verify licensing requirements)", "confidence": "medium"}
        ],
        "precedents": [
            {"name": "Small neighbourhood clinic with daylight waiting", "why_relevant": "Demonstrates compact waiting + consult flow with calming palette.", "source": "Precedent reference (to be curated by architect)"},
            {"name": "Modular clinic fit-out", "why_relevant": "Budget-sensitive phased fit-out with durable finishes.", "source": "Precedent reference (to be curated by architect)"}
        ],
        "material_options": [
            {"item": "Vitrified/porcelain flooring (matte)", "pros": ["Durable", "Easy to clean", "Cost-effective"], "cons": ["Can feel hard/cold without accents"], "source": "General material practice"},
            {"item": "High-pressure laminate / washable paint", "pros": ["Budget-friendly", "Low maintenance"], "cons": ["Needs edge/detail quality control"], "source": "General material practice"}
        ],
        "assumptions": ["No site photos/survey provided; recommendations are generic.", "No local code documents provided."],
        "risks": ["Local healthcare licensing/fire requirements may affect layout.", "Existing shell services may constrain plumbing locations."],
        "evidence": ["Client request (sample_task.json)"],
        "warnings": ["All code/zoning/licensing items require licensed architect and local-authority confirmation."]
    }


def _mock_design(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "ok",
        "summary": "Two concept options prepared for a 180 sqm clinic shell; both prioritize clear flow and daylight.",
        "concept_options": [
            {
                "name": "Option A - Linear Spine",
                "big_idea": "A clear public spine from entry to waiting, with clinical rooms off a controlled corridor.",
                "planning_strategy": "Reception anchors entry; waiting faces daylight; consult/procedure rooms along one service spine; staff/storage at rear.",
                "circulation": "Single main corridor minimizes dead space; separates public and staff/clinical movement.",
                "materials_palette": ["Matte vitrified floor", "Warm off-white washable paint", "Wood-laminate reception accent", "Frosted glass for privacy"],
                "pros": ["Simple wayfinding", "Efficient services run", "Cost-effective partitioning"],
                "cons": ["Less flexible for future expansion", "Corridor needs daylight borrowing"],
                "estimated_area_sqm": 180
            },
            {
                "name": "Option B - Courtyard/Light Pocket",
                "big_idea": "Waiting wraps a borrowed-light pocket (or planter) to create a calm center.",
                "planning_strategy": "Public zone around light pocket; clinical rooms clustered for privacy; pharmacy visible from reception.",
                "circulation": "Looped public circulation with controlled staff access behind reception.",
                "materials_palette": ["Terrazzo-look porcelain", "Soft green/neutral palette", "Linen-texture laminate", "Clear + frosted glazing"],
                "pros": ["Stronger patient experience", "Better daylight distribution", "Flexible waiting zoning"],
                "cons": ["Slightly higher fit-out cost", "Needs careful coordination for services"],
                "estimated_area_sqm": 180
            }
        ],
        "comparison": [
            {"criterion": "Patient experience", "option_a": "Good", "option_b": "Very good", "option_c": "-"},
            {"criterion": "Cost sensitivity", "option_a": "Best", "option_b": "Moderate", "option_c": "-"},
            {"criterion": "Construction simplicity", "option_a": "Best", "option_b": "Moderate", "option_c": "-"},
            {"criterion": "Daylight to waiting", "option_a": "Good", "option_b": "Very good", "option_c": "-"}
        ],
        "assumptions": ["Areas are preliminary; confirm after measured survey.", "No structural changes assumed."],
        "open_questions_for_architect": ["Confirm shell dimensions/column grid.", "Confirm plumbing points for toilet/procedure room.", "Select preferred option for costed development."],
        "evidence": ["Brief & program (T1)", "Research pack (T2)"],
        "warnings": ["Not for construction or code-compliance sign-off; architect review required."]
    }


def _mock_bim(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "ok",
        "summary": "Read-only documentation/model QA checklist prepared. No model changes executed.",
        "checks": [
            {"item": "Project information (name/number/address) filled", "result": "unknown", "note": "Verify in model/project settings."},
            {"item": "Sheet naming/numbering follows office standard", "result": "unknown", "note": "Review sheet index."},
            {"item": "Room tags and areas present", "result": "unknown", "note": "Confirm room schedule coverage."},
            {"item": "Door/window schedules match plans", "result": "unknown", "note": "Cross-check schedule vs plan views."},
            {"item": "Accessibility clearances indicated", "result": "unknown", "note": "Architect to confirm code requirements."}
        ],
        "proposed_actions": [
            {"tool": "revit", "action": "Create/refresh room schedule with Name/Number/Area", "target": "Schedules", "requires_approval": True, "risk": "low"},
            {"tool": "revit", "action": "Apply view template to floor plan sheets for consistent graphics", "target": "Plan views/sheets", "requires_approval": True, "risk": "medium"},
            {"tool": "autocad", "action": "Run drawing standards audit (layers/text/dims)", "target": "DWG set", "requires_approval": True, "risk": "low"}
        ],
        "drawing_issue_log": [
            {"severity": "medium", "location": "General", "issue": "No model/files provided for automated checks; run on actual project files.", "owner": "BIM/Architect"}
        ],
        "assumptions": ["No Revit/AutoCAD file was attached; this is a template checklist."],
        "evidence": ["Task description"],
        "warnings": ["All Revit/AutoCAD write actions require explicit human approval."]
    }


def _mock_qa(task: dict[str, Any], user_prompt: str) -> dict[str, Any]:
    # Simple heuristic: PASS if context contains key outputs; otherwise FAIL.
    has_brief = "project_brief" in user_prompt
    has_research = "site_context" in user_prompt or "precedents" in user_prompt
    has_design = "concept_options" in user_prompt
    missing = []
    if not has_brief:
        missing.append("Project brief/program missing")
    if not has_research:
        missing.append("Research/precedent pack missing")
    if not has_design:
        missing.append("Concept options missing")
    decision = "PASS" if not missing else "FAIL"
    issues = [{"severity": "high", "issue": m, "evidence": "Not found in provided context"} for m in missing]
    # Always include a compliance flag
    issues.append({"severity": "medium", "issue": "Code/zoning/accessibility not verified against local authority requirements", "evidence": "No local code documents provided"})
    return {
        "status": "ok",
        "decision": decision,
        "summary": "Package reviewed. Deliverables present as drafts; compliance items require licensed architect confirmation." if decision == "PASS" else "Package incomplete; see issues.",
        "requirement_checks": [
            {"requirement": "Project brief present", "result": "pass" if has_brief else "fail", "note": "Structured brief included" if has_brief else "Missing"},
            {"requirement": "Research includes evidence/assumptions", "result": "pass" if has_research else "fail", "note": "Sources/assumptions stated" if has_research else "Missing"},
            {"requirement": "Concept options provided", "result": "pass" if has_design else "fail", "note": "Options with trade-offs included" if has_design else "Missing"},
            {"requirement": "No unsupported compliance claims", "result": "pass", "note": "Compliance flagged for verification"}
        ],
        "issues": issues,
        "remediation_steps": (["Provide missing deliverables: " + ", ".join(missing)] if missing else []) + [
            "Confirm surveyed area and shell constraints.",
            "Have licensed architect verify accessibility/fire/healthcare requirements before client issue."
        ],
        "approval_required": True,
        "warnings": ["Human architect approval required before client-facing delivery or any model write action."]
    }
