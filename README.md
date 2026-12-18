# Architecture AI Workforce

Architecture AI Workforce is a local-first, AI-powered multi-agent platform for architecture firms. It orchestrates specialized agents to plan, research, design, document, and validate architecture tasks — with human-in-the-loop approvals, activity tracking, report management, and a live dashboard.

> **Important:** Agents assist the team. Licensed architects remain responsible for design decisions, code compliance, safety, and final approvals.

---

## What this project does

This system turns a client request into structured, reviewable deliverables through a controlled workflow:

1. A task/request is created (sample task or custom task from dashboard).
2. The **Studio Manager** plans the work and assigns it to specialist agents.
3. Agents execute steps in dependency order (brief → research → design → QA, etc.).
4. Outputs are saved as JSON/Markdown artifacts.
5. QA checks completeness and evidence and returns **PASS/FAIL**.
6. Sensitive actions stop at **human approval**.
7. Everything is tracked in a local **SQLite database** and visible in the dashboard.

---

## Key features

- **6 specialized AI agents** for architecture workflows
- **Multi-agent orchestration** with dependency-based execution
- **Workflow automation** (JSON/YAML workflow definitions)
- **Human-in-the-loop approvals** for sensitive/client-facing actions
- **Local-first operation** (works in mock mode without external AI)
- **Ollama support** for local LLM runs (`auto | mock | ollama`)
- **Live dashboard** (Python stdlib server, no frontend build required)
- **6 individual agent dashboards** (one page per agent)
- **Task creation UI** ("Ask / Create Anything")
- **Main SQLite DB** for runs, steps, artifacts, approvals, tasks, reports, activity
- **Report upload & tracking** (agent-generated + manual uploads)
- **Activity log** for auditable run/step/action history
- **Artifact viewer** for generated JSON/Markdown outputs

---

## The 6 agents

| Agent | Role | What it does | Main outputs |
|---|---|---|---|
| **Studio Manager** | Orchestrator | Understands the request, creates an execution plan, assigns work, enforces approvals | Execution plan, proposal package coordination |
| **Brief & Program Agent** | Specialist | Converts client input into a clear project brief and space program | Project brief, space program, assumptions, open questions |
| **Research & Precedent Agent** | Specialist | Collects context/precedents/material options with evidence and assumptions | Research pack, precedents, risks, source notes |
| **Design Assistant Agent** | Specialist | Generates concept options, planning strategy, and comparison (draft) | Concept options, comparison matrix, design notes |
| **Documentation / BIM Agent** | Specialist | Performs read-only drawing/model QA checks and proposes approval-gated actions | Drawing/model checklist, issue log, proposed Revit/AutoCAD actions |
| **QA & Compliance Reviewer** | Reviewer | Checks completeness, evidence, and brief alignment; flags compliance risks | PASS/FAIL QA report, issues, remediation steps |

---

## Architecture (how it works)

```text
User / Task Request
        ↓
Studio Manager (plan + dependencies + approvals)
        ↓
Specialist Agents (execute assigned steps)
        ↓
Shared Run State + Artifacts + Logs
        ↓
QA & Compliance Review (PASS / FAIL)
        ↓
Human Approval (if required)
        ↓
Final Deliverables (brief / concept / QA / proposal)
```

### Execution model
- Workflow steps run in **dependency order**.
- Each step produces structured output (JSON).
- Human-readable artifacts are generated for key steps (e.g., brief, QA report, proposal draft).
- If QA fails (when configured), delivery is blocked for remediation.
- Approval-required steps are marked **pending** until approved/rejected.

### Run states
Typical states:
`planning → running → awaiting_approval / review / completed`

Other states:
`failed`, `cancelled`, `blocked` (depending on workflow/policy).

---

## Dashboard (live control center)

The dashboard is a local web app (Python built-in server) for monitoring and managing the workforce.

### Dashboard pages
- **Overview (`/`)** — main control center, stats, run controls, 6 agent cards
- **Agent Dashboards (`/agent/<agent_id>`)** — dedicated dashboard for each of the 6 agents
- **Ask / Create Task (`/tasks`)** — create custom tasks/requests and optionally run them now
- **Reports / Uploads (`/reports`)** — view agent reports and upload manual reports
- **Activity Log (`/activity`)** — track runs, steps, uploads, approvals, actions
- **Main DB (`/db`)** — inspect SQLite records (runs, steps, artifacts, reports, tasks, approvals, activity)
- **Run / Artifact pages** — inspect run details and generated files

### What you can do from the dashboard
- Run a workflow (mock/auto/ollama)
- Create a custom architecture task
- Open each agent’s dashboard and see its latest data/output
- Upload reports and assign them to an agent
- Approve/reject pending approvals
- View activity and database records
- Open generated artifacts (brief, QA report, proposal, JSON outputs)

---

## Main database (SQLite)

The project uses a local SQLite database to store operational data:

**DB file:** `data/workforce.db`

### Tables
- `runs` — workflow run metadata and status
- `steps` — agent step execution records
- `artifacts` — generated artifact records
- `approvals` — approval requests/decisions
- `activity` — activity/audit log
- `reports` — agent-generated and manually uploaded reports
- `tasks` — custom tasks created from dashboard

The dashboard syncs run outputs into the DB so you can monitor everything in one place.

---

## Project structure

```text
architecture-ai-workforce/
  app/
    main.py            # CLI entry point
    orchestrator.py    # workflow execution engine
    llm.py             # LLM client (auto/mock/ollama)
    store.py           # run folders, logs, artifact saving
    db.py              # SQLite DB (main data store)
    dashboard.py       # local dashboard web app
  config/
    agents.json        # agent definitions
    settings.json      # runtime/orchestration settings
    *.yaml             # readable config copies
  prompts/             # agent system prompts (editable)
  workflows/           # workflow definitions (JSON/YAML)
  templates/           # deliverable templates
  data/
    sample_task.json   # sample input task
    uploads/           # uploaded report files
    workforce.db       # main SQLite DB (created at runtime)
  outputs/             # run outputs (plans, logs, artifacts)
  README.md
  requirements.txt
  .env.example
```

---

## Quick start

### 1. Requirements
- **Python 3.10+**
- (Optional) **Ollama** for local LLM mode

### 2. Install dependencies
```powershell
cd "C:\Users\Aum\Documents\Default Project\architecture-ai-workforce"
python -m pip install -r requirements.txt
```

### 3. Run a workflow (CLI)
Mock mode (no Ollama required):
```powershell
python -m app.main --task data/sample_task.json --workflow workflows/client_intake_to_proposal.json --mode mock
```

Auto mode (uses Ollama if available, otherwise mock):
```powershell
python -m app.main --task data/sample_task.json --workflow workflows/client_intake_to_proposal.json --mode auto
```

Ollama mode:
```powershell
python -m app.main --task data/sample_task.json --workflow workflows/client_intake_to_proposal.json --mode ollama
```

### 4. Start the dashboard
```powershell
python -m app.dashboard --port 8787
```
Open: `http://127.0.0.1:8787`

---

## Workflows included

- **`client_intake_to_proposal`** — Client inquiry → brief → research → concept → QA → proposal package
- **`concept_design_study`** — Brief → precedents → concept options → QA review
- **`drawing_issue_qa`** — Read-only documentation/model QA → QA report (approval-gated actions)

You can select workflows from the dashboard or run them via CLI.

---

## Example outputs (generated per run)

Each run creates a folder in `outputs/<run_id>/` with:
- `plan.json` — manager plan
- `task.json` — task input snapshot
- `workflow.json` — workflow used
- `state.json` — final run state (steps, approvals, artifacts)
- `run.log` — event log
- `artifacts/` — generated files, such as:
  - `project_brief.md`
  - `qa_report.md`
  - `proposal_draft.md`
  - agent JSON outputs (`T1_...json`, `T2_...json`, etc.)

---

## Human approval & safety rules

This project is designed for controlled, auditable AI assistance.

### Approval required for
- Client/external communications
- Authority submissions
- Contract/fee commitments
- Final design or code-compliance sign-off
- Destructive file/model changes
- Any Revit/AutoCAD write action

### Safe auto-run actions (default)
- Drafting and summarizing
- Read-only analysis/checks
- Internal comparisons and checklists

### Quality gate
- QA returns **PASS/FAIL** with evidence-based issues
- Missing evidence or unsupported claims should fail review
- Compliance/code/zoning conclusions must be verified by licensed professionals

---

## Customization guide

You can adapt this system to your studio by editing:

- **Agents:** `config/agents.json` (roles, tools, prompts)
- **Prompts:** `prompts/*.md` (agent behavior and output format)
- **Workflows:** `workflows/*.json` / `.yaml` (steps, dependencies, approvals)
- **Settings:** `config/settings.json` (mode, model, retries, approval policy)
- **Templates:** `templates/*.md` (deliverable formats)
- **UI/monitoring:** `app/dashboard.py`
- **Execution logic:** `app/orchestrator.py`

---

## Recommended next upgrades

- Connect a real LLM (Ollama) and tune prompts for your studio standards
- Add FastAPI backend + auth for multi-user access
- Add PostgreSQL/pgvector for document retrieval (RAG)
- Connect real project sources (emails, docs, sheets, BIM exports)
- Integrate Revit/AutoCAD tools with strict approval-gated write actions
- Add PDF/XLSX export pipeline for client-ready deliverables
- Add role-based access and audit exports

---

## Tech stack

- **Python** (orchestration, dashboard, DB layer)
- **SQLite** (main local database)
- **Ollama (optional)** for local LLM inference
- **JSON/YAML/Markdown** for configs, prompts, workflows, and artifacts

---

## License

Add your preferred license (e.g., MIT) before publishing publicly.
