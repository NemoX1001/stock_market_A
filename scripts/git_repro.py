"""Git reproducibility helpers shared by production data pipelines."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path


ALLOWED_DIRTY_ENV = "STOCK_REPRO_ALLOWED_DIRTY_PATHS"


def _porcelain_paths(output: str) -> list[str]:
    paths: list[str] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        value = line[3:]
        if " -> " in value:
            value = value.split(" -> ", 1)[1]
        paths.append(value.strip().strip('"'))
    return paths


def allowed_dirty_paths() -> set[str]:
    raw = os.environ.get(ALLOWED_DIRTY_ENV, "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def git_state(project_root: Path) -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=project_root, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    output = subprocess.run(
        ["git", "status", "--porcelain"], cwd=project_root, check=True,
        capture_output=True, text=True,
    ).stdout
    dirty_paths = set(_porcelain_paths(output))
    dirty = bool(dirty_paths - allowed_dirty_paths())
    return commit, dirty


def working_tree_fingerprint(project_root: Path) -> dict[str, object]:
    """Return auditable Git metadata without requiring a clean worktree."""
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=project_root, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=project_root, check=True,
        capture_output=True, text=True,
    ).stdout
    diff = subprocess.run(
        ["git", "diff", "--binary", "HEAD"], cwd=project_root, check=True,
        capture_output=True,
    ).stdout
    return {
        "commit": commit,
        "dirty_paths": _porcelain_paths(status),
        "diff_sha256": hashlib.sha256(diff).hexdigest(),
    }
