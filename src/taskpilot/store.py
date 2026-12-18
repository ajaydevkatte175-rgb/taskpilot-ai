"""Local state: the mock workspace, run records and audit logs under one folder."""

from __future__ import annotations

import os
import secrets
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from .models import RunRecord
from .tools.workspace import Workspace

DEFAULT_DIR = Path(os.environ.get("TASKPILOT_STATE_DIR", ".taskpilot"))


def fixture_text() -> str:
    """The starting workspace shipped with the package."""
    return resources.files("taskpilot").joinpath("data/workspace.json").read_text("utf-8")


class Store:
    def __init__(self, root: Path = DEFAULT_DIR) -> None:
        self.root = root
        self.workspace_path = root / "workspace.json"
        self.runs_dir = root / "runs"
        self.audit_dir = root / "audit"

    def load_workspace(self) -> Workspace:
        if not self.workspace_path.exists():
            self.reset()
        return Workspace.load(self.workspace_path)

    def save_workspace(self, workspace: Workspace) -> None:
        workspace.save(self.workspace_path)

    def reset(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.workspace_path.write_text(fixture_text(), encoding="utf-8")

    @staticmethod
    def new_run_id() -> str:
        return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"

    def audit_path(self, run_id: str) -> Path:
        return self.audit_dir / f"{run_id}.jsonl"

    def save_run(self, record: RunRecord) -> Path:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        path = self.runs_dir / f"{record.run_id}.json"
        path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
        return path

    def load_run(self, run_id: str) -> RunRecord:
        path = self.runs_dir / f"{run_id}.json"
        if not path.exists():
            raise FileNotFoundError(f"no run {run_id} in {self.runs_dir}")
        return RunRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def runs(self) -> list[RunRecord]:
        if not self.runs_dir.exists():
            return []
        records = [
            RunRecord.model_validate_json(p.read_text(encoding="utf-8"))
            for p in self.runs_dir.glob("*.json")
        ]
        return sorted(records, key=lambda r: r.started_at, reverse=True)
