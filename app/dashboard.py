from __future__ import annotations

import json
import html
import threading
import os
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, parse_qs

from . import db

BASE_DIR = Path(__file__).resolve().parents[1]
OUTPUTS = BASE_DIR / "outputs"
UPLOADS = BASE_DIR / "data" / "uploads"
CONFIG_AGENTS = BASE_DIR / "config" / "agents.json"
WORKFLOWS_DIR = BASE_DIR / "workflows"

RUN_LOCK = threading.Lock()
RUN_STATUS = {"running": False, "last_message": "Ready", "last_run": None}


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def load_runs():
    runs = []
    if not OUTPUTS.exists():
        return runs
    for d in sorted(OUTPUTS.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        state = load_json(d / "state.json", {})
        if state:
            runs.append({"run_id": d.name, "path": d, "state": state})
    return runs


def load_agents():
    return load_json(CONFIG_AGENTS, {"agents": []}).get("agents", [])


def load_workflows():
    items = []
    for p in sorted(WORKFLOWS_DIR.glob("*.json")):
        obj = load_json(p, {})
        if obj:
            items.append({"file": p.name, "id": obj.get("id", p.stem), "name": obj.get("name", p.stem), "description": obj.get("description", "")})
    return items


def agent_color(agent_id: str) -> str:
    return {"studio_manager": "#8b5cf6","brief_program": "#3b82f6","research_precedent": "#06b6d4","design_assistant": "#f59e0b","documentation_bim": "#10b981","qa_compliance": "#ef4444"}.get(agent_id, "#6366f1")


def esc(v):
    return html.escape(str(v if v is not None else ""))


def pill(status: str) -> str:
    s = (status or "").lower()
    cls = "ok" if s in ("completed", "ok", "pass", "approved","new") else "warn" if s in ("awaiting_approval", "review", "running", "planning", "pending") else "bad" if s in ("failed", "cancelled", "fail", "blocked", "rejected") else "idle"
    return f'<span class="pill {cls}"><span class="dot"></span>{esc(status or "unknown")}</span>'


def sync_db():
    db.init_db()
    runs = load_runs()
    for run in runs:
        state = run["state"]
        run_id = run["run_id"]
        db.upsert_run(state, str(run["path"]))
        for a in state.get("approvals", []):
            db.upsert_approval(run_id, a)
        for art in state.get("artifacts", []):
            db.upsert_artifact(run_id, art)
            # also register agent-generated report in reports table if not uploaded
            name = Path(str(art.get("path",""))).name
            if name:
                existing = db.query("SELECT id FROM reports WHERE stored_path=? LIMIT 1", (str(run["path"] / art.get("path","")),))
                if not existing:
                    db.add_report(art.get("agent",""), f"{name} ({run_id})", name, str(run["path"] / art.get("path","")), notes="Auto-captured from run artifact", source="agent")
        for sid, info in (state.get("steps") or {}).items():
            summary = ""
            for art in state.get("artifacts", []):
                if art.get("step") == sid and str(art.get("path","")).endswith('.json'):
                    obj = load_json(run["path"]/art["path"], {})
                    summary = str(obj.get("summary") or obj.get("objective") or obj.get("decision") or "")[:300]
                    break
            db.upsert_step(run_id, sid, info, summary)
            # activity
            existing = db.query("SELECT id FROM activity WHERE run_id=? AND kind=? AND message LIKE ? LIMIT 1", (run_id, 'step', f"%{sid}%"))
            if not existing:
                db.log_activity('step', f"{sid} {info.get('title','')} -> {info.get('status','')}", agent_id=info.get('agent',''), run_id=run_id, meta={"step":sid,"status":info.get('status')})
    # ensure at least one activity
    return runs


def latest_agent_info(runs):
    info = {}
    for run in runs:
        state = run.get("state", {})
        for sid, step in (state.get("steps") or {}).items():
            aid = step.get("agent")
            if not aid or aid in info: continue
            summary = ""; output_obj = {}
            for art in state.get("artifacts", []):
                if art.get("step") == sid and str(art.get("path", "")).endswith(".json"):
                    output_obj = load_json(run["path"] / art["path"], {})
                    summary = str(output_obj.get("summary") or output_obj.get("objective") or output_obj.get("decision") or "")[:260]
                    break
            info[aid] = {"status": step.get("status","unknown"), "last_run": run["run_id"], "step": sid, "title": step.get("title",""), "summary": summary, "output": output_obj}
        if "studio_manager" not in info and state.get("plan"):
            info["studio_manager"] = {"status":"completed","last_run":run["run_id"],"step":"plan","title":"Execution plan","summary":str(state["plan"].get("objective",""))[:260],"output":state.get("plan",{})}
    return info


def start_run_bg(task_file: str, workflow_file: str, mode: str):
    def worker():
        with RUN_LOCK:
            if RUN_STATUS["running"]: return
            RUN_STATUS["running"] = True
            RUN_STATUS["last_message"] = f"Running {workflow_file}..."
        try:
            from .orchestrator import Orchestrator
            orch = Orchestrator(base_dir=BASE_DIR, mode=mode)
            run_dir = orch.run(task_path=BASE_DIR / task_file, workflow_path=BASE_DIR / workflow_file)
            db.log_activity('run', f'Run completed: {run_dir.name}', run_id=run_dir.name, meta={'workflow':workflow_file,'mode':mode})
            RUN_STATUS["last_message"] = f"Completed: {run_dir.name}"
            RUN_STATUS["last_run"] = run_dir.name
        except Exception as e:
            db.log_activity('error', f'Run failed: {e}', meta={'workflow':workflow_file})
            RUN_STATUS["last_message"] = f"Error: {e}"
        finally:
            RUN_STATUS["running"] = False
    threading.Thread(target=worker, daemon=True).start()


def layout(title: str, body: str, active: str = "", extra_script: str = "{}"):
    agents = load_agents()
    agent_links = ''.join([f"<a class='subnav {'active' if active=='agent:'+a['id'] else ''}' href='/agent/{esc(a['id'])}' style='--ac:{agent_color(a['id'])}'><span class='navdot' style='background:{agent_color(a['id'])}'></span>{esc(a['name'].replace(' Agent','').replace('Studio ','').replace(' & Compliance Reviewer',' QA'))}</a>" for a in agents])
    return f"""<!doctype html><html><head><meta charset='utf-8'/><meta name='viewport' content='width=device-width,initial-scale=1'/>
<title>{esc(title)}</title>
<style>
:root{{--bg:#060b17;--s:#111c30;--s2:#17243b;--line:#263454;--text:#ecf2ff;--muted:#93a4bf;--blue:#3b82f6;--violet:#8b5cf6;--cyan:#22d3ee;--green:#10b981;--amber:#f59e0b;--red:#ef4444}}
*{{box-sizing:border-box}} html{{scroll-behavior:smooth}}
body{{margin:0;font-family:Inter,Segoe UI,Arial,sans-serif;color:var(--text);background:var(--bg);min-height:100vh;overflow-x:hidden}}
body::before{{content:"";position:fixed;inset:-20%;background:radial-gradient(600px 300px at 15% 10%,rgba(99,102,241,.25),transparent),radial-gradient(500px 260px at 85% 15%,rgba(34,211,238,.18),transparent),radial-gradient(500px 260px at 50% 90%,rgba(16,185,129,.12),transparent);pointer-events:none;animation:bgFloat 14s ease-in-out infinite alternate}}
@keyframes bgFloat{{0%{{transform:translateY(0)}}100%{{transform:translateY(-20px)}}}}
.shell{{display:grid;grid-template-columns:260px 1fr;min-height:100vh}}
.side{{background:linear-gradient(180deg,#0d1526,#0a1120);border-right:1px solid #1f2b42;padding:22px 16px;position:sticky;top:0;height:100vh;overflow:auto}}
.logo{{font-size:20px;font-weight:800;line-height:1.2;margin-bottom:6px;background:linear-gradient(90deg,#fff,#93c5fd,#c4b5fd);-webkit-background-clip:text;background-clip:text;color:transparent}}
.side .muted{{font-size:12px;color:var(--muted);margin-bottom:18px}}
.nav a{{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:12px;color:#d7e3f7;margin-bottom:6px;border:1px solid transparent;transition:all .2s ease}}
.nav a:hover{{background:#152138;border-color:#2a3a58;transform:translateX(3px);text-decoration:none}}
.nav a.active{{background:linear-gradient(135deg,#1d2f52,#1a2542);border-color:#3b5990;box-shadow:inset 0 0 0 1px #5b7fc044}}
.nav .section{{font-size:11px;color:#7f93b2;text-transform:uppercase;letter-spacing:.8px;margin:14px 8px 8px}}
.subnav{{font-size:13px;padding:9px 10px}}
.navdot{{width:8px;height:8px;border-radius:50%;flex:0 0 8px}}
.main{{padding:26px}}
.top{{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:22px;animation:slideDown .6s ease}}
.top h1{{margin:0;font-size:30px}} .top p{{margin:6px 0 0 0;color:var(--muted)}}
.pills{{display:flex;gap:8px;flex-wrap:wrap}} .live-dot{{width:10px;height:10px;border-radius:50%;background:#10b981;box-shadow:0 0 0 rgba(16,185,129,.7);animation:pulse 1.8s infinite;display:inline-block}}
@keyframes pulse{{0%{{box-shadow:0 0 0 0 rgba(16,185,129,.8)}}70%{{box-shadow:0 0 0 10px rgba(16,185,129,0)}}100%{{box-shadow:0 0 0 0 rgba(16,185,129,0)}}}}
.grid{{display:grid;gap:16px}} .stats{{grid-template-columns:repeat(5,minmax(0,1fr));margin-bottom:20px}}
.card{{background:linear-gradient(180deg,rgba(30,42,66,.95),rgba(16,26,45,.96));border:1px solid var(--line);border-radius:20px;padding:18px;box-shadow:0 12px 30px rgba(0,0,0,.28);animation:fadeUp .6s ease both}}
.hover:hover{{transform:translateY(-4px);transition:transform .25s ease, box-shadow .25s ease;box-shadow:0 18px 40px rgba(0,0,0,.35)}}
.stat .label{{color:var(--muted);font-size:13px}} .stat .value{{font-size:34px;font-weight:800;margin-top:8px}}
.bar{{height:5px;border-radius:999px;margin-top:14px;background:#24314d;overflow:hidden}} .bar>i{{display:block;height:100%;border-radius:999px;animation:grow 1.2s ease}}
@keyframes grow{{from{{width:0}}}} @keyframes fadeUp{{from{{opacity:0;transform:translateY(14px)}}to{{opacity:1;transform:translateY(0)}}}} @keyframes slideDown{{from{{opacity:0;transform:translateY(-10px)}}to{{opacity:1;transform:translateY(0)}}}} @keyframes pop{{from{{opacity:.6;transform:scale(.96) translateY(8px)}}to{{opacity:1;transform:scale(1)}}}} @keyframes fadeIn{{from{{opacity:0}}to{{opacity:1}}}}
.agents{{grid-template-columns:repeat(3,minmax(0,1fr));margin-bottom:20px}}
.agent{{position:relative;overflow:hidden;cursor:pointer}} .agent::before{{content:"";position:absolute;inset:0 0 auto 0;height:4px;background:var(--accent)}}
.head{{display:flex;align-items:center;gap:12px;margin-bottom:10px}} .avatar{{width:46px;height:46px;border-radius:14px;display:flex;align-items:center;justify-content:center;font-weight:800;background:linear-gradient(135deg,var(--accent),#ffffff22)}}
.name{{font-weight:700}} .role{{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.8px}} .goal{{font-size:14px;line-height:1.55;color:#dbe6f8;min-height:42px;margin:10px 0}}
.meta{{display:flex;justify-content:space-between;font-size:12px;color:var(--muted);gap:8px}} .summary{{font-size:12px;color:#a9bad3;margin-top:10px;line-height:1.5;min-height:34px}}
.pill{{display:inline-flex;align-items:center;gap:6px;padding:5px 10px;border-radius:999px;font-size:11px;font-weight:700;background:#24314d;border:1px solid #33445f}}
.pill .dot{{width:7px;height:7px;border-radius:50%;background:#94a3b8}} .pill.ok{{background:#062e25;color:#6ee7b7;border-color:#0f766e}} .pill.ok .dot{{background:#34d399}}
.pill.warn{{background:#3a2a07;color:#fcd34d;border-color:#a16207}} .pill.warn .dot{{background:#fbbf24}} .pill.bad{{background:#3a1212;color:#fca5a5;border-color:#b91c1c}} .pill.bad .dot{{background:#f87171}} .pill.idle{{background:#1e293b;color:#cbd5e1}}
.two{{display:grid;grid-template-columns:1.6fr 1fr;gap:16px;margin-bottom:20px}} .twoe{{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:20px}}
table{{width:100%;border-collapse:collapse}} th,td{{padding:10px 8px;border-bottom:1px solid var(--line);text-align:left;font-size:13px;vertical-align:top}} th{{font-size:11px;color:#a8b8cf;text-transform:uppercase;letter-spacing:.6px}}
a{{color:#7dd3fc;text-decoration:none}} a:hover{{text-decoration:underline}}
.btn{{background:#16233a;border:1px solid #2a3a58;color:#e5edff;padding:10px 14px;border-radius:12px;font-size:13px;cursor:pointer;transition:all .2s ease;display:inline-block}}
.btn:hover{{transform:translateY(-2px);box-shadow:0 8px 20px rgba(0,0,0,.25)}} .btn.primary{{background:linear-gradient(135deg,#2563eb,#7c3aed);border-color:#6d7ff0}} .btn.green{{background:linear-gradient(135deg,#059669,#10b981);border-color:#34d399}}
.field label{{display:block;font-size:12px;color:var(--muted);margin-bottom:6px}} .field input,.field select,.field textarea{{width:100%;background:#0f1a2d;color:var(--text);border:1px solid #31415f;border-radius:10px;padding:10px 12px;font:inherit}}
.field textarea{{min-height:110px;resize:vertical}} .formgrid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}} .full{{grid-column:1/-1}}
.toolbar{{display:flex;gap:10px;flex-wrap:wrap;align-items:end}} pre{{white-space:pre-wrap;background:#091223;border:1px solid #21304b;padding:14px;border-radius:12px;overflow:auto;font-size:12.5px;line-height:1.55}}
.muted{{color:var(--muted)}} .mono{{font-family:ui-monospace,Consolas,monospace}}
.modal-bg{{position:fixed;inset:0;background:rgba(2,6,23,.72);display:none;align-items:center;justify-content:center;padding:24px;z-index:60;backdrop-filter:blur(8px)}} .modal-bg.show{{display:flex;animation:fadeIn .2s}}
.modal{{width:min(980px,100%);max-height:86vh;overflow:auto;background:linear-gradient(180deg,#17243b,#101a2d);border:1px solid #344766;border-radius:22px;padding:22px;box-shadow:0 25px 70px rgba(0,0,0,.55);animation:pop .25s}}
.close{{float:right;background:#22314a;border:1px solid #3a4d6c;color:#fff;border-radius:10px;padding:7px 11px;cursor:pointer}} .tag{{display:inline-block;margin:4px 6px 0 0;padding:5px 9px;border-radius:8px;background:#0f1a2e;border:1px solid #2c3d5d;font-size:12px;color:#cbd5e1}}
.toast{{position:fixed;right:20px;bottom:20px;background:#16233a;border:1px solid #35507a;color:#fff;padding:12px 16px;border-radius:12px;box-shadow:0 10px 30px rgba(0,0,0,.35);opacity:0;transform:translateY(10px);transition:all .25s ease;z-index:80}} .toast.show{{opacity:1;transform:translateY(0)}}
.kv{{display:grid;grid-template-columns:150px 1fr;gap:8px;font-size:14px}} .k{{color:var(--muted)}}
@media (max-width:1100px){{.shell{{grid-template-columns:1fr}}.side{{position:relative;height:auto}}.stats{{grid-template-columns:repeat(2,1fr)}}.agents{{grid-template-columns:repeat(2,1fr)}}.two,.twoe{{grid-template-columns:1fr}}}}
@media (max-width:700px){{.stats,.agents,.formgrid{{grid-template-columns:1fr}}.main{{padding:16px}}}}
</style></head><body>
<div class='shell'>
  <aside class='side'>
    <div class='logo'>Architecture AI<br/>Workforce</div>
    <div class='muted'>NOVA-style control center</div>
    <nav class='nav'>
      <div class='section'>Main</div>
      <a class='{'active' if active=='overview' else ''}' href='/'><span class='navdot' style='background:#60a5fa'></span>Overview</a>
      <a class='{'active' if active=='tasks' else ''}' href='/tasks'><span class='navdot' style='background:#c084fc'></span>Ask / Create Task</a>
      <a class='{'active' if active=='reports' else ''}' href='/reports'><span class='navdot' style='background:#34d399'></span>Reports / Uploads</a>
      <a class='{'active' if active=='activity' else ''}' href='/activity'><span class='navdot' style='background:#fbbf24'></span>Activity Log</a>
      <a class='{'active' if active=='db' else ''}' href='/db'><span class='navdot' style='background:#f87171'></span>Main DB</a>
      <div class='section'>6 Agent Dashboards</div>
      {agent_links}
    </nav>
  </aside>
  <main class='main'>{body}</main>
</div>
<div class='modal-bg' id='modalBg' onclick="if(event.target===this)closeModal()"><div class='modal'><button class='close' onclick='closeModal()'>Close</button><div id='modalContent'></div></div></div>
<div class='toast' id='toast'></div>
<script>
const APP={{agents:{extra_script}}};
function toast(msg){{const t=document.getElementById('toast');t.textContent=msg;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2600);}}
function closeModal(){{document.getElementById('modalBg').classList.remove('show');}}
document.addEventListener('keydown',e=>{{if(e.key==='Escape')closeModal()}});
function escapeHtml(s){{return String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');}}
function openAgent(id){{const a=APP.agents[id]; if(!a) return; const tools=(a.tools||[]).map(t=>`<span class='tag'>${{escapeHtml(t)}}</span>`).join(''); const out=a.last&&a.last.output?JSON.stringify(a.last.output,null,2):'No output yet.';
 document.getElementById('modalContent').innerHTML=`<div style='display:flex;gap:14px;align-items:center;margin-bottom:10px'><div class='avatar' style='--accent:${{a.color}};width:56px;height:56px;font-size:20px'>${{a.initials}}</div><div><h3 style='margin:0'>${{a.name}}</h3><div class='muted'>${{a.role}} • <span class=mono>${{a.id}}</span></div></div><div style='margin-left:auto'>${{a.statusPill}}</div></div>
 <p style='line-height:1.7;color:#dbe6f8'>${{escapeHtml(a.goal)}}</p><div class='kv'><div class='k'>Prompt</div><div class='mono'>${{escapeHtml(a.prompt)}}</div><div class='k'>Tools</div><div>${{tools}}</div><div class='k'>Last run</div><div>${{a.last&&a.last.last_run?`<a href='/run/${{a.last.last_run}}'>${{a.last.last_run}}</a>`:'-'}}</div><div class='k'>Last step</div><div>${{escapeHtml((a.last&&a.last.step)||'-')}} - ${{escapeHtml((a.last&&a.last.title)||'')}}</div></div>
 <h4 style='margin:18px 0 8px 0'>Latest output data</h4><pre>${{escapeHtml(out)}}</pre><div style='margin-top:12px'><a class='btn' href='/agent/${{a.id}}'>Open Agent Dashboard</a></div>`; document.getElementById('modalBg').classList.add('show');}}
async function runWorkflow(){{const fd=new FormData(document.getElementById('runForm')); toast('Starting run...'); const r=await fetch('/api/run',{{method:'POST',body:fd}}); const j=await r.json(); toast(j.message||'Done'); setTimeout(()=>location.reload(),2500);}}
async function setApproval(runId, stepId, decision){{const r=await fetch('/api/approval',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{run_id:runId,step_id:stepId,decision}})}}); const j=await r.json(); toast(j.message||'Updated'); setTimeout(()=>location.reload(),800);}}
</script></body></html>""".encode('utf-8')

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = unquote(self.path.split('?',1)[0])
        runs = sync_db(); agents = load_agents(); latest = latest_agent_info(runs); workflows = load_workflows()
        if path == '/': return self.page_overview(runs, agents, latest, workflows)
        if path == '/tasks': return self.page_tasks(workflows)
        if path == '/reports': return self.page_reports(agents)
        if path == '/activity': return self.page_activity()
        if path == '/db': return self.page_db()
        if path == '/api/state': return self.respond(200, json.dumps(RUN_STATUS).encode(), 'application/json')
        if path.startswith('/agent/'): return self.page_agent(path.split('/')[-1], runs, agents, latest)
        if path.startswith('/run/'): return self.page_run(path[len('/run/'):].strip('/'))
        if path.startswith('/artifact/'):
            parts = path[len('/artifact/'):].lstrip('/').split('/',1)
            if len(parts)==2: return self.page_artifact(parts[0], parts[1])
        if path.startswith('/upload/'):
            name = Path(path[len('/upload/'):]).name
            p = UPLOADS / name
            if p.exists(): return self.respond(200, p.read_bytes(), 'application/octet-stream')
        return self.respond(404,b'Not found','text/plain')

    def do_POST(self):
        path = unquote(self.path.split('?',1)[0])
        if path == '/api/run':
            form = self.read_form()
            if RUN_STATUS.get('running'):
                return self.respond(200, json.dumps({'ok':False,'message':'A run is already in progress.'}).encode(),'application/json')
            task = form.get('task','data/sample_task.json'); workflow=form.get('workflow','workflows/client_intake_to_proposal.json'); mode=form.get('mode','mock')
            db.log_activity('action', f'Run requested ({mode})', meta={'task':task,'workflow':workflow,'mode':mode})
            start_run_bg(task, workflow, mode)
            return self.respond(200, json.dumps({'ok':True,'message':f'Run started ({mode})'}).encode(),'application/json')
        if path == '/api/approval':
            data = self.read_json()
            run_id=data.get('run_id'); step_id=data.get('step_id'); decision=data.get('decision')
            state_path = OUTPUTS/str(run_id)/'state.json'; state=load_json(state_path,None)
            if not state: return self.respond(404,json.dumps({'ok':False,'message':'Run not found'}).encode(),'application/json')
            for a in state.get('approvals',[]):
                if a.get('step_id')==step_id:
                    a['status']='approved' if decision=='approve' else 'rejected'; a['decided_at']=datetime.utcnow().isoformat()+'Z'
                    db.upsert_approval(run_id,a)
                    db.log_activity('approval', f"{step_id} {a['status']}", agent_id=a.get('agent',''), run_id=run_id)
            pending=[a for a in state.get('approvals',[]) if a.get('status')=='pending']
            if not pending and state.get('status')=='awaiting_approval':
                state['status']='completed' if any(a.get('status')=='approved' for a in state.get('approvals',[])) else 'review'
            save_json(state_path,state); db.upsert_run(state,str(OUTPUTS/str(run_id)))
            return self.respond(200,json.dumps({'ok':True,'message':'Approval updated'}).encode(),'application/json')
        if path == '/tasks/create':
            form = self.read_form()
            title=form.get('title','New task').strip(); desc=form.get('description','').strip(); req=form.get('requested_by','User').strip(); workflow=form.get('workflow','workflows/client_intake_to_proposal.json')
            task_obj={"title":title,"client":req,"project_type":form.get('project_type','Architecture project'),"location":form.get('location','TBD'),"description":desc,"deliverables":[x.strip() for x in form.get('deliverables','project brief, concept options, QA report').split(',') if x.strip()],"constraints":[x.strip() for x in form.get('constraints','').split('\n') if x.strip()],"approval_mode":"sensitive"}
            task_id=db.add_task(title,desc,req,workflow,json.dumps(task_obj,ensure_ascii=False))
            task_file=BASE_DIR/'data'/f'task_{task_id}.json'; save_json(task_file, task_obj)
            db.log_activity('task', f'Task created: {title}', meta={'task_id':task_id,'workflow':workflow})
            if form.get('run_now')=='1':
                start_run_bg(str(task_file.relative_to(BASE_DIR)).replace('\\','/'), workflow, form.get('mode','mock'))
                db.log_activity('action', f'Task {task_id} run started', meta={'task_id':task_id})
            self.redirect('/tasks?created=1'); return
        if path == '/reports/upload':
            form, files = self.read_multipart()
            agent_id=form.get('agent_id','studio_manager'); title=form.get('title','Report'); notes=form.get('notes','')
            up = files.get('file')
            if up and up.get('filename'):
                UPLOADS.mkdir(parents=True, exist_ok=True)
                safe = f"{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{Path(up['filename']).name}"
                stored = UPLOADS/safe
                stored.write_bytes(up['content'])
                db.add_report(agent_id,title,up['filename'],str(stored),notes=notes,source='upload')
                db.log_activity('upload', f'Report uploaded: {title}', agent_id=agent_id, meta={'filename':up['filename']})
            self.redirect('/reports?uploaded=1'); return
        self.respond(404,b'Not found','text/plain')

    def log_message(self, fmt, *args): return
    def respond(self, code, data: bytes, content_type='text/html; charset=utf-8'):
        self.send_response(code); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def redirect(self, location):
        self.send_response(303); self.send_header('Location',location); self.send_header('Content-Length','0'); self.end_headers()
    def read_json(self):
        l=int(self.headers.get('Content-Length',0)); b=self.rfile.read(l) if l else b'{}'
        try: return json.loads(b.decode('utf-8') or '{}')
        except Exception: return {}
    def read_form(self):
        ctype=self.headers.get('Content-Type',''); l=int(self.headers.get('Content-Length',0)); b=self.rfile.read(l) if l else b''
        if 'application/json' in ctype:
            try: return json.loads(b.decode('utf-8') or '{}')
            except Exception: return {}
        if 'multipart/form-data' in ctype:
            form, _ = self.parse_multipart(ctype,b); return form
        try:
            from urllib.parse import parse_qs as _pq
            return {k:v[0] for k,v in _pq(b.decode('utf-8'), keep_blank_values=True).items()}
        except Exception: return {}
    def read_multipart(self):
        ctype=self.headers.get('Content-Type',''); l=int(self.headers.get('Content-Length',0)); b=self.rfile.read(l) if l else b''
        return self.parse_multipart(ctype,b)
    def parse_multipart(self, ctype, body: bytes):
        form={}; files={}
        if 'boundary=' not in ctype: return form, files
        boundary = ctype.split('boundary=')[-1].strip().strip('"').encode()
        parts = body.split(b'--'+boundary)
        for part in parts:
            if not part or part in (b'--\r\n', b'--'): continue
            if b'\r\n\r\n' not in part: continue
            head, content = part.split(b'\r\n\r\n',1)
            content = content.rstrip(b'\r\n')
            if content.endswith(b'--'): content = content[:-2].rstrip(b'\r\n')
            headers = head.decode('utf-8',errors='ignore')
            name=''; filename=''
            for line in headers.split('\r\n'):
                if line.lower().startswith('content-disposition'):
                    for seg in line.split(';'):
                        seg=seg.strip()
                        if seg.startswith('name='): name=seg[5:].strip('"')
                        if seg.startswith('filename='): filename=seg[9:].strip('"')
            if filename: files[name]={'filename':filename,'content':content}
            elif name: form[name]=content.decode('utf-8',errors='ignore')
        return form, files

    def agent_cards(self, agents, latest):
        agent_js={}; cards=[]
        for i,a in enumerate(agents):
            aid=a['id']; last=latest.get(aid,{}); status=last.get('status','idle'); color=agent_color(aid)
            initials=''.join([w[0] for w in a['name'].split()[:2]]).upper(); summary=esc(last.get('summary') or 'No run yet. Ready for assignment.')
            agent_js[aid]={"id":aid,"name":a['name'],"role":a.get('role',''),"goal":a.get('goal',''),"prompt":a.get('prompt',''),"tools":a.get('tools',[]),"writes_files":a.get('writes_files',False),"color":color,"initials":initials,"statusPill":pill(status),"last":last}
            cards.append(f"""<div class='card agent hover' style='--accent:{color};animation-delay:{0.05*i}s' onclick="openAgent('{esc(aid)}')"><div class='head'><div class='avatar' style='--accent:{color}'>{esc(initials)}</div><div style='flex:1'><div class='name'>{esc(a['name'])}</div><div class='role'>{esc(a.get('role',''))}</div></div><div>{pill(status)}</div></div><div class='goal'>{esc(a.get('goal',''))}</div><div class='meta'><span>Step: <span class='mono'>{esc(last.get('step','-'))}</span></span><a href='/agent/{esc(aid)}'>open dashboard →</a></div><div class='summary'>{summary}</div></div>""")
        return ''.join(cards), agent_js

    def page_overview(self, runs, agents, latest, workflows):
        counts=db.counts(); total=len(runs)
        awaiting=sum(1 for r in runs if r['state'].get('status')=='awaiting_approval'); completed=sum(1 for r in runs if r['state'].get('status')=='completed')
        pending_total=sum(len([x for x in r['state'].get('approvals',[]) if x.get('status')=='pending']) for r in runs)
        active=sum(1 for a in agents if latest.get(a['id'],{}).get('status')=='completed')
        stats=f"""<div class='grid stats'>
<div class='card stat hover'><div class='label'>Total Runs</div><div class='value'>{total}</div><div class='bar'><i style='width:{min(100,total*20)}%;background:linear-gradient(90deg,#3b82f6,#22d3ee)'></i></div></div>
<div class='card stat hover'><div class='label'>Awaiting Approval</div><div class='value' style='color:#fcd34d'>{awaiting}</div><div class='bar'><i style='width:{min(100,awaiting*30)}%;background:linear-gradient(90deg,#f59e0b,#fb7185)'></i></div></div>
<div class='card stat hover'><div class='label'>Completed Runs</div><div class='value' style='color:#6ee7b7'>{completed}</div><div class='bar'><i style='width:{(completed/max(total,1))*100}%;background:linear-gradient(90deg,#10b981,#22c55e)'></i></div></div>
<div class='card stat hover'><div class='label'>Active Agents</div><div class='value' style='color:#c4b5fd'>{active}/{len(agents)}</div><div class='bar'><i style='width:{(active/max(len(agents),1))*100}%;background:linear-gradient(90deg,#8b5cf6,#3b82f6)'></i></div></div>
<div class='card stat hover'><div class='label'>DB Records</div><div class='value' style='color:#93c5fd'>{sum(counts.values())}</div><div class='bar'><i style='width:100%;background:linear-gradient(90deg,#06b6d4,#3b82f6)'></i></div></div></div>"""
        wf_opts=''.join([f"<option value='workflows/{esc(w['file'])}'>{esc(w['name'])}</option>" for w in workflows])
        control=f"""<div class='card hover' style='margin-bottom:20px'><div style='display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px'><div><h2 style='margin:0'>Run Control Center</h2><div class='muted' style='margin-top:4px'>Run workflows from dashboard (creates outputs + DB records)</div></div><div class='pill {"warn" if RUN_STATUS.get("running") else "ok"}'><span class='dot'></span>{'running' if RUN_STATUS.get('running') else 'ready'}</div></div>
<form id='runForm' class='toolbar' onsubmit='event.preventDefault();runWorkflow()'><div class='field'><label>Workflow</label><select name='workflow'>{wf_opts}</select></div><div class='field'><label>Task file</label><input name='task' value='data/sample_task.json'/></div><div class='field'><label>Mode</label><select name='mode'><option value='mock'>mock</option><option value='auto'>auto</option><option value='ollama'>ollama</option></select></div><div><button class='btn primary' type='submit'>▶ Run Workflow</button></div></form><div class='muted' style='margin-top:10px'>Last: {esc(RUN_STATUS.get('last_message','Ready'))} • Pending approvals: {pending_total}</div></div>"""
        cards, agent_js = self.agent_cards(agents, latest)
        rows=[]
        for r in runs[:10]:
            s=r['state']; pending=len([x for x in s.get('approvals',[]) if x.get('status')=='pending'])
            rows.append(f"<tr><td><a href='/run/{esc(r['run_id'])}'>{esc(r['run_id'])}</a></td><td>{esc(s.get('task_title',''))}</td><td>{pill(str(s.get('status','')))}</td><td>{esc(s.get('mode',''))}</td><td>{pending}</td></tr>")
        recent_reports=db.query("SELECT * FROM reports ORDER BY id DESC LIMIT 8")
        rep_rows=''.join([f"<tr><td>{esc((r['ts'] or '')[:19].replace('T',' '))}</td><td>{esc(r['agent_id'])}</td><td>{esc(r['title'])}</td><td class='muted'>{esc(r['source'])}</td></tr>" for r in recent_reports]) or "<tr><td colspan='4' class='muted'>No reports yet</td></tr>"
        body=f"""<div class='top'><div><h1>Overview Dashboard</h1><p><span class='live-dot'></span> Main control center • all agents, activity, DB and reports</p></div><div class='pills'><span class='pill ok'><span class='dot'></span>DB connected</span><a class='btn' href='/tasks'>+ Create Task</a></div></div>
{stats}{control}
<div style='display:flex;justify-content:space-between;align-items:center;margin:8px 0 14px 0'><h2 style='margin:0'>6 Agent Dashboards</h2><div class='muted'>Click card for popup / open full agent dashboard</div></div>
<div class='grid agents'>{cards}</div>
<div class='two'><div class='card hover'><h3 style='margin-top:0'>Recent Runs</h3><table><tr><th>Run</th><th>Task</th><th>Status</th><th>Mode</th><th>Pending</th></tr>{''.join(rows) or '<tr><td colspan=5 class=muted>No runs yet</td></tr>'}</table></div>
<div class='card hover'><h3 style='margin-top:0'>Recent Reports (all agents)</h3><table><tr><th>Time</th><th>Agent</th><th>Report</th><th>Source</th></tr>{rep_rows}</table><div style='margin-top:12px'><a class='btn' href='/reports'>Open Reports</a></div></div></div>"""
        self.respond(200, layout('Overview - Architecture AI Workforce', body, 'overview', json.dumps(agent_js, ensure_ascii=False)))

    def page_agent(self, agent_id, runs, agents, latest):
        agent = next((a for a in agents if a['id']==agent_id), None)
        if not agent: return self.respond(404,b'Agent not found','text/plain')
        color=agent_color(agent_id); last=latest.get(agent_id,{})
        steps=db.query("SELECT * FROM steps WHERE agent_id=? ORDER BY id DESC LIMIT 20", (agent_id,))
        arts=db.query("SELECT * FROM artifacts WHERE agent_id=? ORDER BY id DESC LIMIT 20", (agent_id,))
        reps=db.query("SELECT * FROM reports WHERE agent_id=? ORDER BY id DESC LIMIT 20", (agent_id,))
        acts=db.query("SELECT * FROM activity WHERE agent_id=? ORDER BY id DESC LIMIT 20", (agent_id,))
        done=sum(1 for s in steps if s.get('status')=='completed'); total=len(steps)
        kpis=f"""<div class='grid stats' style='grid-template-columns:repeat(4,minmax(0,1fr))'>
<div class='card stat hover'><div class='label'>Steps (DB)</div><div class='value'>{total}</div><div class='bar'><i style='width:100%;background:{color}'></i></div></div>
<div class='card stat hover'><div class='label'>Completed</div><div class='value' style='color:#6ee7b7'>{done}</div><div class='bar'><i style='width:{(done/max(total,1))*100}%;background:linear-gradient(90deg,#10b981,#34d399)'></i></div></div>
<div class='card stat hover'><div class='label'>Artifacts</div><div class='value'>{len(arts)}</div><div class='bar'><i style='width:100%;background:linear-gradient(90deg,#3b82f6,#22d3ee)'></i></div></div>
<div class='card stat hover'><div class='label'>Reports</div><div class='value'>{len(reps)}</div><div class='bar'><i style='width:100%;background:linear-gradient(90deg,#f59e0b,#fb7185)'></i></div></div></div>"""
        step_rows=''.join([f"<tr><td><a href='/run/{esc(s['run_id'])}'>{esc(s['run_id'])}</a></td><td>{esc(s['step_id'])}</td><td>{esc(s['title'])}</td><td>{pill(s.get('status',''))}</td><td class='muted'>{esc((s.get('summary') or '')[:90])}</td></tr>" for s in steps]) or "<tr><td colspan=5 class='muted'>No steps yet</td></tr>"
        art_rows=''.join([f"<tr><td>{esc(a['run_id'])}</td><td>{esc(a['step_id'])}</td><td><a href='/artifact/{esc(a['run_id'])}/{esc(a['name'])}'>{esc(a['name'])}</a></td><td>{esc(a['type'])}</td></tr>" for a in arts]) or "<tr><td colspan=4 class='muted'>No artifacts yet</td></tr>"
        rep_rows=[]
        for r in reps:
            stored=(r.get('stored_path','') or '').replace('\\','/')
            link = f"/artifact/{esc(Path(stored).parts[-3])}/{esc(r['filename'])}" if 'outputs' in stored else f"/upload/{esc(Path(stored).name)}"
            rep_rows.append(f"<tr><td>{esc((r['ts'] or '')[:19].replace('T',' '))}</td><td>{esc(r['title'])}</td><td><a href='{link}'>{esc(r['filename'])}</a></td><td class='muted'>{esc(r['source'])}</td></tr>")
        rep_rows=''.join(rep_rows) or "<tr><td colspan=4 class='muted'>No reports yet</td></tr>"
        act_rows=''.join([f"<tr><td class='muted'>{esc((a['ts'] or '')[:19].replace('T',' '))}</td><td>{esc(a['kind'])}</td><td>{esc(a['message'])}</td><td>{esc(a['run_id'])}</td></tr>" for a in acts]) or "<tr><td colspan=4 class='muted'>No activity yet</td></tr>"
        out = json.dumps(last.get('output',{}), indent=2, ensure_ascii=False) if last.get('output') else 'No output yet. Run a workflow to generate data.'
        body=f"""<div class='top'><div><h1 style='display:flex;align-items:center;gap:12px'><span class='avatar' style='--accent:{color};width:52px;height:52px'>{esc(''.join([w[0] for w in agent['name'].split()[:2]]).upper())}</span>{esc(agent['name'])}</h1><p>{esc(agent.get('goal',''))}</p></div><div class='pills'>{pill(last.get('status','idle'))}<span class='pill idle'><span class='dot'></span>{esc(agent.get('role'))}</span></div></div>
{kpis}
<div class='twoe'><div class='card hover'><h3 style='margin-top:0'>Agent Config</h3><div class='kv'><div class='k'>ID</div><div class='mono'>{esc(agent['id'])}</div><div class='k'>Role</div><div>{esc(agent.get('role'))}</div><div class='k'>Prompt</div><div class='mono'>{esc(agent.get('prompt'))}</div><div class='k'>Writes files</div><div>{'Yes' if agent.get('writes_files') else 'No'}</div><div class='k'>Tools</div><div>{''.join([f"<span class='tag'>{esc(t)}</span>" for t in agent.get('tools',[])])}</div></div></div>
<div class='card hover'><h3 style='margin-top:0'>Latest Output Data</h3><pre>{esc(out)}</pre></div></div>
<div class='card hover' style='margin-bottom:20px'><h3 style='margin-top:0'>Step History</h3><table><tr><th>Run</th><th>Step</th><th>Title</th><th>Status</th><th>Summary</th></tr>{step_rows}</table></div>
<div class='twoe'><div class='card hover'><h3 style='margin-top:0'>Artifacts / Files</h3><table><tr><th>Run</th><th>Step</th><th>File</th><th>Type</th></tr>{art_rows}</table></div>
<div class='card hover'><h3 style='margin-top:0'>Reports Uploaded / Generated</h3><table><tr><th>Time</th><th>Title</th><th>File</th><th>Source</th></tr>{rep_rows}</table></div></div>
<div class='card hover'><h3 style='margin-top:0'>Activity</h3><table><tr><th>Time</th><th>Kind</th><th>Message</th><th>Run</th></tr>{act_rows}</table></div>"""
        self.respond(200, layout(f"{agent['name']} - Dashboard", body, f'agent:{agent_id}', '{}'))

    def page_tasks(self, workflows):
        wf_opts=''.join([f"<option value='workflows/{esc(w['file'])}'>{esc(w['name'])}</option>" for w in workflows])
        tasks=db.query("SELECT * FROM tasks ORDER BY id DESC LIMIT 30")
        rows=''.join([f"<tr><td>{esc(t['id'])}</td><td>{esc((t['created_at'] or '')[:19].replace('T',' '))}</td><td>{esc(t['title'])}</td><td>{esc(t['requested_by'])}</td><td>{esc(t['assigned_workflow'])}</td><td>{pill(t.get('status','new'))}</td></tr>" for t in tasks]) or "<tr><td colspan=6 class='muted'>No tasks yet</td></tr>"
        body=f"""<div class='top'><div><h1>Ask / Create Anything</h1><p>Create a task for the AI workforce (saved in main DB). You can also run it now.</p></div></div>
<div class='twoe'><div class='card hover'><h3 style='margin-top:0'>Create New Task</h3>
<form method='POST' action='/tasks/create' class='formgrid'>
<div class='field'><label>Title</label><input name='title' placeholder='e.g. Clinic interior concept' required></div>
<div class='field'><label>Requested by</label><input name='requested_by' placeholder='Client / PM / Architect'></div>
<div class='field'><label>Project type</label><input name='project_type' placeholder='Residential / Clinic / Office'></div>
<div class='field'><label>Location</label><input name='location' placeholder='City, State'></div>
<div class='field full'><label>Description / What do you need?</label><textarea name='description' placeholder='Describe what to create...' required></textarea></div>
<div class='field'><label>Deliverables (comma separated)</label><input name='deliverables' value='project brief, concept options, QA report, proposal draft'></div>
<div class='field'><label>Workflow</label><select name='workflow'>{wf_opts}</select></div>
<div class='field full'><label>Constraints (one per line)</label><textarea name='constraints' placeholder='Budget...\nTimeline...'></textarea></div>
<div class='field'><label>Mode</label><select name='mode'><option value='mock'>mock</option><option value='auto'>auto</option><option value='ollama'>ollama</option></select></div>
<div class='field'><label>Run now?</label><select name='run_now'><option value='1'>Yes, create + run now</option><option value='0'>No, just save task</option></select></div>
<div class='full'><button class='btn primary' type='submit'>Create Task</button></div></form></div>
<div class='card hover'><h3 style='margin-top:0'>Saved Tasks (Main DB)</h3><table><tr><th>ID</th><th>Created</th><th>Title</th><th>By</th><th>Workflow</th><th>Status</th></tr>{rows}</table></div></div>"""
        self.respond(200, layout('Tasks - Architecture AI Workforce', body, 'tasks', '{}'))

    def page_reports(self, agents):
        agent_opts=''.join([f"<option value='{esc(a['id'])}'>{esc(a['name'])}</option>" for a in agents])
        reports=db.query("SELECT * FROM reports ORDER BY id DESC LIMIT 100")
        rows=[]
        for r in reports:
            stored=(r.get('stored_path','') or '').replace('\\','/')
            link = f"/artifact/{esc(Path(stored).parts[-3])}/{esc(r['filename'])}" if 'outputs' in stored else f"/upload/{esc(Path(stored).name)}"
            rows.append(f"<tr><td>{esc((r['ts'] or '')[:19].replace('T',' '))}</td><td>{esc(r['agent_id'])}</td><td>{esc(r['title'])}</td><td><a href='{link}'>{esc(r['filename'])}</a></td><td>{esc(r['source'])}</td><td class='muted'>{esc((r.get('notes','') or '')[:60])}</td></tr>")
        body=f"""<div class='top'><div><h1>Reports / Uploads</h1><p>Check all agent-generated and manually uploaded reports (stored in main DB).</p></div></div>
<div class='twoe'><div class='card hover'><h3 style='margin-top:0'>Upload Report</h3>
<form method='POST' action='/reports/upload' enctype='multipart/form-data' class='formgrid'>
<div class='field'><label>Agent</label><select name='agent_id'>{agent_opts}</select></div>
<div class='field'><label>Report title</label><input name='title' placeholder='e.g. Site visit report' required></div>
<div class='field full'><label>Notes</label><textarea name='notes' placeholder='Any notes...'></textarea></div>
<div class='field full'><label>File</label><input type='file' name='file' required></div>
<div class='full'><button class='btn primary' type='submit'>Upload Report</button></div></form></div>
<div class='card hover'><h3 style='margin-top:0'>How it works</h3><div class='muted' style='line-height:1.8'>• Agent run artifacts auto-sync into this report list.<br>• Upload any report and assign it to one of the 6 agents.<br>• Every report is tracked in SQLite main DB.<br>• Open agent dashboard to see that agent's reports only.</div></div></div>
<div class='card hover'><h3 style='margin-top:0'>All Reports</h3><table><tr><th>Time</th><th>Agent</th><th>Title</th><th>File</th><th>Source</th><th>Notes</th></tr>{''.join(rows) or '<tr><td colspan=6 class=muted>No reports yet</td></tr>'}</table></div>"""
        self.respond(200, layout('Reports - Architecture AI Workforce', body, 'reports', '{}'))

    def page_activity(self):
        rows=db.query("SELECT * FROM activity ORDER BY id DESC LIMIT 200")
        body_rows=''.join([f"<tr><td class='muted'>{esc((r['ts'] or '')[:19].replace('T',' '))}</td><td>{esc(r['kind'])}</td><td>{esc(r['agent_id'])}</td><td>{esc(r['run_id'])}</td><td>{esc(r['message'])}</td></tr>" for r in rows]) or "<tr><td colspan=5 class='muted'>No activity yet</td></tr>"
        body=f"""<div class='top'><div><h1>Activity Log</h1><p>Track runs, agent steps, uploads, tasks and approvals.</p></div></div>
<div class='card hover'><table><tr><th>Time</th><th>Kind</th><th>Agent</th><th>Run</th><th>Message</th></tr>{body_rows}</table></div>"""
        self.respond(200, layout('Activity - Architecture AI Workforce', body, 'activity', '{}'))

    def page_db(self):
        counts=db.counts()
        cards=''.join([f"<div class='card stat hover'><div class='label'>{esc(k)}</div><div class='value'>{v}</div></div>" for k,v in counts.items()])
        sections=[]
        for table in ['runs','steps','artifacts','reports','tasks','approvals','activity']:
            rows=db.query(f"SELECT * FROM {table} ORDER BY {'id' if table!='runs' else 'rowid'} DESC LIMIT 10")
            if not rows:
                sections.append(f"<div class='card hover' style='margin-bottom:16px'><h3 style='margin-top:0'>{esc(table)}</h3><div class='muted'>No rows</div></div>"); continue
            cols=list(rows[0].keys())[:7]
            head=''.join([f'<th>{esc(c)}</th>' for c in cols])
            body_rows=''.join(['<tr>'+''.join([f'<td class="muted">{esc(str(r.get(c,""))[:60])}</td>' for c in cols])+'</tr>' for r in rows])
            sections.append(f"<div class='card hover' style='margin-bottom:16px'><h3 style='margin-top:0'>{esc(table)} (latest 10)</h3><div style='overflow:auto'><table><tr>{head}</tr>{body_rows}</table></div></div>")
        body=f"""<div class='top'><div><h1>Main DB</h1><p>SQLite database: <span class='mono'>{esc(str(db.DB_PATH))}</span></p></div></div>
<div class='grid' style='grid-template-columns:repeat(7,minmax(0,1fr));gap:12px;margin-bottom:20px'>{cards}</div>{''.join(sections)}"""
        self.respond(200, layout('Main DB - Architecture AI Workforce', body, 'db', '{}'))

    def page_run(self, run_id):
        run_dir = OUTPUTS / run_id
        state = load_json(run_dir / 'state.json', None)
        if not state: return self.respond(404,b'Run not found','text/plain')
        step_rows=''.join([f"<tr><td>{esc(k)}</td><td>{esc(v.get('title',''))}</td><td>{esc(v.get('agent',''))}</td><td>{pill(str(v.get('status','')))}</td></tr>" for k,v in (state.get('steps') or {}).items()])
        art_rows=[]
        for a in state.get('artifacts',[]):
            p=str(a.get('path','')); name=p.split('/')[-1]
            art_rows.append(f"<tr><td>{esc(a.get('step',''))}</td><td>{esc(a.get('agent',''))}</td><td><a href='/artifact/{esc(run_id)}/{esc(name)}'>{esc(name)}</a></td><td>{esc(a.get('type',''))}</td></tr>")
        appr_rows=''.join([f"<tr><td>{esc(a.get('step_id',''))}</td><td>{esc(a.get('reason',''))}</td><td>{pill(str(a.get('status','')))}</td><td><button class='btn green' onclick=\"setApproval('{esc(run_id)}','{esc(a.get('step_id'))}','approve')\">Approve</button> <button class='btn' onclick=\"setApproval('{esc(run_id)}','{esc(a.get('step_id'))}','reject')\">Reject</button></td></tr>" for a in state.get('approvals',[])]) or "<tr><td colspan=4 class='muted'>No approvals</td></tr>"
        body=f"""<div class='top'><div><h1>Run {esc(run_id)}</h1><p>{esc(state.get('task_title',''))}</p></div><div>{pill(str(state.get('status','')))}</div></div>
<div class='twoe'><div class='card hover'><h3 style='margin-top:0'>Steps</h3><table><tr><th>ID</th><th>Title</th><th>Agent</th><th>Status</th></tr>{step_rows}</table></div>
<div class='card hover'><h3 style='margin-top:0'>Approvals</h3><table><tr><th>Step</th><th>Reason</th><th>Status</th><th>Action</th></tr>{appr_rows}</table></div></div>
<div class='card hover' style='margin-bottom:16px'><h3 style='margin-top:0'>Artifacts</h3><table><tr><th>Step</th><th>Agent</th><th>File</th><th>Type</th></tr>{''.join(art_rows)}</table></div>
<div class='card hover'><h3 style='margin-top:0'>Plan / State</h3><pre>{esc(json.dumps(state.get('plan',{}), indent=2, ensure_ascii=False))}</pre></div>"""
        self.respond(200, layout(f'Run {run_id}', body, 'overview', '{}'))

    def page_artifact(self, run_id, name):
        safe=Path(name).name; path=OUTPUTS/run_id/'artifacts'/safe
        if not path.exists(): return self.respond(404,b'Not found','text/plain')
        text=path.read_text(encoding='utf-8',errors='replace')
        if safe.endswith('.json'):
            try: text=json.dumps(json.loads(text), indent=2, ensure_ascii=False)
            except Exception: pass
        body=f"""<div class='top'><div><h1>{esc(safe)}</h1><p>Run <a href='/run/{esc(run_id)}'>{esc(run_id)}</a></p></div></div><div class='card hover'><pre>{esc(text)}</pre></div>"""
        self.respond(200, layout(safe, body, 'overview', '{}'))


def main(port: int = 8787):
    db.init_db(); sync_db()
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f"Dashboard running at http://127.0.0.1:{port}")
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()

if __name__ == '__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('--port', type=int, default=8787); args=p.parse_args(); main(args.port)
