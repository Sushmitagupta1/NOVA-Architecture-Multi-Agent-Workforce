from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "workforce.db"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    conn = connect()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            task_title TEXT,
            workflow_id TEXT,
            status TEXT,
            mode TEXT,
            started_at TEXT,
            completed_at TEXT,
            source_path TEXT
        );
        CREATE TABLE IF NOT EXISTS steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT,
            step_id TEXT,
            agent_id TEXT,
            title TEXT,
            status TEXT,
            started_at TEXT,
            completed_at TEXT,
            artifact_path TEXT,
            summary TEXT,
            UNIQUE(run_id, step_id)
        );
        CREATE TABLE IF NOT EXISTS artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT,
            step_id TEXT,
            agent_id TEXT,
            name TEXT,
            path TEXT,
            type TEXT,
            created_at TEXT,
            UNIQUE(run_id, path)
        );
        CREATE TABLE IF NOT EXISTS approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT,
            step_id TEXT,
            agent_id TEXT,
            reason TEXT,
            status TEXT,
            created_at TEXT,
            decided_at TEXT,
            UNIQUE(run_id, step_id, reason)
        );
        CREATE TABLE IF NOT EXISTS activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            kind TEXT,
            agent_id TEXT,
            run_id TEXT,
            message TEXT,
            meta_json TEXT
        );
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            agent_id TEXT,
            title TEXT,
            filename TEXT,
            stored_path TEXT,
            notes TEXT,
            source TEXT
        );
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            title TEXT,
            description TEXT,
            requested_by TEXT,
            status TEXT,
            task_json TEXT,
            assigned_workflow TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def log_activity(kind: str, message: str, agent_id: str = "", run_id: str = "", meta: dict[str, Any] | None = None) -> None:
    conn = connect()
    conn.execute(
        "INSERT INTO activity(ts,kind,agent_id,run_id,message,meta_json) VALUES(?,?,?,?,?,?)",
        (now(), kind, agent_id, run_id, message, json.dumps(meta or {}, ensure_ascii=False)),
    )
    conn.commit()
    conn.close()


def upsert_run(state: dict[str, Any], source_path: str = "") -> None:
    conn = connect()
    conn.execute(
        """INSERT INTO runs(run_id,task_title,workflow_id,status,mode,started_at,completed_at,source_path)
             VALUES(?,?,?,?,?,?,?,?)
             ON CONFLICT(run_id) DO UPDATE SET task_title=excluded.task_title, workflow_id=excluded.workflow_id,
             status=excluded.status, mode=excluded.mode, started_at=excluded.started_at, completed_at=excluded.completed_at, source_path=excluded.source_path""",
        (
            state.get("run_id"), state.get("task_title"), state.get("workflow"), state.get("status"), state.get("mode"),
            state.get("started_at"), state.get("completed_at"), source_path,
        ),
    )
    conn.commit()
    conn.close()


def upsert_step(run_id: str, step_id: str, info: dict[str, Any], summary: str = "") -> None:
    conn = connect()
    conn.execute(
        """INSERT INTO steps(run_id,step_id,agent_id,title,status,started_at,completed_at,artifact_path,summary)
             VALUES(?,?,?,?,?,?,?,?,?)
             ON CONFLICT(run_id,step_id) DO UPDATE SET agent_id=excluded.agent_id,title=excluded.title,status=excluded.status,
             started_at=excluded.started_at,completed_at=excluded.completed_at,artifact_path=excluded.artifact_path,summary=excluded.summary""",
        (run_id, step_id, info.get("agent"), info.get("title"), info.get("status"), info.get("started_at"), info.get("completed_at"), info.get("artifact"), summary),
    )
    conn.commit()
    conn.close()


def upsert_artifact(run_id: str, art: dict[str, Any]) -> None:
    conn = connect()
    conn.execute(
        """INSERT INTO artifacts(run_id,step_id,agent_id,name,path,type,created_at)
             VALUES(?,?,?,?,?,?,?)
             ON CONFLICT(run_id,path) DO UPDATE SET step_id=excluded.step_id,agent_id=excluded.agent_id,name=excluded.name,type=excluded.type""",
        (run_id, art.get("step"), art.get("agent"), Path(str(art.get("path", ""))).name, art.get("path"), art.get("type"), now()),
    )
    conn.commit()
    conn.close()


def upsert_approval(run_id: str, a: dict[str, Any]) -> None:
    conn = connect()
    conn.execute(
        """INSERT INTO approvals(run_id,step_id,agent_id,reason,status,created_at,decided_at)
             VALUES(?,?,?,?,?,?,?)
             ON CONFLICT(run_id,step_id,reason) DO UPDATE SET status=excluded.status, decided_at=excluded.decided_at, agent_id=excluded.agent_id""",
        (run_id, a.get("step_id"), a.get("agent"), a.get("reason"), a.get("status"), a.get("created_at"), a.get("decided_at")),
    )
    conn.commit()
    conn.close()


def add_report(agent_id: str, title: str, filename: str, stored_path: str, notes: str = "", source: str = "upload") -> None:
    conn = connect()
    conn.execute(
        "INSERT INTO reports(ts,agent_id,title,filename,stored_path,notes,source) VALUES(?,?,?,?,?,?,?)",
        (now(), agent_id, title, filename, stored_path, notes, source),
    )
    conn.commit()
    conn.close()


def add_task(title: str, description: str, requested_by: str, assigned_workflow: str, task_json: str) -> int:
    conn = connect()
    cur = conn.execute(
        "INSERT INTO tasks(created_at,title,description,requested_by,status,task_json,assigned_workflow) VALUES(?,?,?,?,?,?,?)",
        (now(), title, description, requested_by, "new", task_json, assigned_workflow),
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return int(row_id)


def query(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    conn = connect()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def counts() -> dict[str, int]:
    conn = connect()
    out = {}
    for name in ["runs", "steps", "artifacts", "approvals", "activity", "reports", "tasks"]:
        out[name] = conn.execute(f"SELECT COUNT(*) as c FROM {name}").fetchone()["c"]
    conn.close()
    return out
