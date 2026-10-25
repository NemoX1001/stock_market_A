"""Atomic, structured run manifests for the daily production pipeline."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from git_repro import working_tree_fingerprint


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class RunJournal:
    def __init__(self, project_root: Path, trade_date: str, database: str):
        self.project_root = Path(project_root)
        self.run_id = str(uuid.uuid4())
        directory = self.project_root / "reports" / "runs"
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"daily_{trade_date}_{self.run_id}.json"
        self.payload: dict[str, Any] = {
            "schema_version": 1,
            "run_id": self.run_id,
            "trade_date": trade_date,
            "database": database,
            "status": "running",
            "pid": os.getpid(),
            "active_step": None,
            "started_at": _now(),
            "finished_at": None,
            "git": working_tree_fingerprint(self.project_root),
            "sources": [],
            "steps": [],
            "missing_sources": [],
        }
        parent_id = os.environ.get("STOCK_PARENT_RUN_ID")
        if parent_id:
            self.payload["parent_run_id"] = parent_id
        self._write()

    def _write(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(self.payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.path)

    def record_source(self, source: dict[str, Any]) -> None:
        self.payload["sources"].append(dict(source))
        self._write()

    def record_step(
        self, name: str, status: str, elapsed_seconds: float,
        detail: str = "",
    ) -> None:
        self.payload["steps"].append({
            "name": name,
            "status": status,
            "elapsed_seconds": round(elapsed_seconds, 3),
            "detail": detail,
            "recorded_at": _now(),
        })
        self._write()

    def time_step(self, name: str):
        self.payload["active_step"] = {"name": name, "started_at": _now()}
        self._write()
        return _StepTimer(self, name)

    def finalize(self, status: str, missing_sources: list[str] | None = None) -> None:
        self.payload["status"] = status
        self.payload["missing_sources"] = list(missing_sources or [])
        self.payload["finished_at"] = _now()
        self._write()


class _StepTimer:
    def __init__(self, journal: RunJournal, name: str):
        self.journal = journal
        self.name = name
        self.started = time.monotonic()

    def finish(self, status: str, detail: str = "") -> None:
        self.journal.payload["active_step"] = None
        self.journal.record_step(
            self.name, status, time.monotonic() - self.started, detail,
        )
