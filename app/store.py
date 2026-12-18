from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_run_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


@dataclass
class RunStore:
    root: Path
    run_id: str

    @property
    def run_dir(self) -> Path:
        return self.root / self.run_id

    @property
    def artifacts_dir(self) -> Path:
        return self.run_dir / "artifacts"

    @property
    def log_path(self) -> Path:
        return self.run_dir / "run.log"

    def init(self) -> None:
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.log("run.created", {"run_id": self.run_id})

    def log(self, event: str, data: dict[str, Any] | None = None) -> None:
        payload = {"ts": utc_now(), "event": event, "data": data or {}}
        line = json.dumps(payload, ensure_ascii=False)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        print(f"[{payload['ts']}] {event}")

    def write_json(self, name: str, data: Any) -> Path:
        path = self.run_dir / name
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def write_artifact(self, name: str, content: str) -> Path:
        path = self.artifacts_dir / name
        path.write_text(content, encoding="utf-8")
        return path
