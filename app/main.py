from __future__ import annotations

import argparse
import json
from pathlib import Path

from .orchestrator import Orchestrator


def main() -> None:
    parser = argparse.ArgumentParser(description="Architecture AI Workforce - NOVA-style multi-agent runner")
    parser.add_argument("--task", required=True, help="Path to task JSON file")
    parser.add_argument("--workflow", required=True, help="Path to workflow JSON file")
    parser.add_argument("--mode", default="auto", choices=["auto", "mock", "ollama"], help="LLM mode (default: auto)")
    parser.add_argument("--base-dir", default=None, help="Project base dir (default: repo root of this app)")
    args = parser.parse_args()

    base_dir = Path(args.base_dir).resolve() if args.base_dir else Path(__file__).resolve().parents[1]
    task_path = (base_dir / args.task).resolve() if not Path(args.task).is_absolute() else Path(args.task)
    workflow_path = (base_dir / args.workflow).resolve() if not Path(args.workflow).is_absolute() else Path(args.workflow)

    if not task_path.exists():
        raise SystemExit(f"Task file not found: {task_path}")
    if not workflow_path.exists():
        raise SystemExit(f"Workflow file not found: {workflow_path}")

    orch = Orchestrator(base_dir=base_dir, mode=args.mode)
    run_dir = orch.run(task_path=task_path, workflow_path=workflow_path)

    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    print("\n=== RUN COMPLETE ===")
    print(f"Run dir: {run_dir}")
    print(f"Status:  {state.get('status')}")
    print(f"Mode:    {state.get('mode')}")
    approvals = state.get("approvals", [])
    pending = [a for a in approvals if a.get("status") == "pending"]
    if pending:
        print(f"Pending approvals: {len(pending)}")
        for a in pending:
            print(f" - [{a.get('step_id')}] {a.get('reason')}")
    print("Artifacts:")
    for a in state.get("artifacts", []):
        print(f" - {a.get('path')}")


if __name__ == "__main__":
    main()
