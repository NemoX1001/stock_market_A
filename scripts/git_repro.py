"""Git reproducibility helpers shared by production data pipelines."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path, PurePosixPath


ALLOWED_DIRTY_ENV = "STOCK_REPRO_ALLOWED_DIRTY_PATHS"

# Only four-source production publication uses this policy. Frozen research
# continues to use strict git_state(), with its existing compatibility contract.
PUBLICATION_POLICY = "four_sources_non_code_outputs_v1"
RUNNING_RECORD_FILES = frozenset(
    f"{line}/{name}.csv"
    for line in ("m6", "s26", "s27")
    for name in ("daily_log", "trades")
)
RESEARCH_DOCUMENTS = frozenset({
    "docs/CONCEPT_DETERMINISM_RESEARCH.md",
    "docs/EXPANDED_WINDOW_INTEGRITY.md",
    "docs/EXPANDED_WINDOW_RESEARCH.md",
    "docs/HISTORICAL_IDENTITY_REPLAY.md",
    "docs/IDENTITY_CORRECTIONS_V3_RESEARCH.md",
    "docs/MULTI_AXIS_EVENT_RESEARCH.md",
    "docs/NON_ST_UNIVERSE_RESEARCH.md",
    "docs/PROMOTION_COHORT_RESEARCH.md",
    "docs/PROMOTION_DEPENDENCY_RESEARCH.md",
    "docs/SOURCE_COVERAGE_RESEARCH.md",
    "docs/SUSPENSION_EXECUTION_MODEL.md",
})
OUTPUT_SUFFIXES = frozenset({".csv", ".json", ".md", ".txt", ".xlsx", ".png", ".pdf"})


class PublicationWorktreeError(RuntimeError):
    def __init__(self, message: str, state: dict[str, object]):
        super().__init__(message)
        self.state = state


def _status_entries(project_root: Path) -> list[tuple[str, str]]:
    """NUL records preserve Unicode, newlines and both ends of renames/copies."""
    result = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=project_root, check=True, capture_output=True,
    )
    records = os.fsdecode(result.stdout).split("\0")
    entries: list[tuple[str, str]] = []
    index = 0
    while index < len(records) and records[index]:
        record = records[index]
        if len(record) < 4 or record[2] != " ":
            raise RuntimeError("无法解析 Git 状态，拒绝放行")
        status, path = record[:2], record[3:]
        entries.append((status, path))
        index += 1
        if "R" in status or "C" in status:
            if index >= len(records) or not records[index]:
                raise RuntimeError("Git 重命名记录不完整，拒绝放行")
            entries.append((status, records[index]))
            index += 1
    return entries


def non_code_output(path: str) -> bool:
    """Explicit, fail-closed classification, with no code/config exceptions."""
    relative = PurePosixPath(path)
    if (relative.is_absolute() or ".." in relative.parts or "\\" in path
            or relative.as_posix() != path):
        return False
    if path in RUNNING_RECORD_FILES or path in RESEARCH_DOCUMENTS:
        return True
    parts = relative.parts
    if path == "auto_run.log":
        return True
    if len(parts) >= 2 and parts[0] == "logs" and relative.suffix == ".log":
        return True
    if len(parts) >= 2 and parts[0] == "reports":
        return relative.suffix in OUTPUT_SUFFIXES
    if len(parts) == 3 and parts[0] in {"m6", "s26", "s27"}:
        return ((parts[1] == "plans" and relative.suffix == ".md")
                or (parts[1] == "signals" and relative.suffix == ".csv"))
    return False


def publication_worktree_status(project_root: Path) -> dict[str, object]:
    """Classify and hash allowed changes without hiding actual Git dirt."""
    root = Path(project_root)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    allowed: dict[str, str] = {}
    blocked: set[str] = set()
    entries = _status_entries(root)
    for status, path in entries:
        target = root / path
        safe_status = status in {" M", "M ", "MM", "A ", "AM", "??"}
        symlink = any(p.is_symlink() for p in (target, *target.parents)
                      if p != root and root in p.parents)
        # Renames, deletions, conflicts, type changes and executable/symlink
        # outputs need review too, even if their destination is an allowed path.
        if (not safe_status or not non_code_output(path) or symlink
                or not target.is_file() or target.stat().st_mode & 0o111):
            blocked.add(path)
            continue
        try:
            allowed[path] = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            raise RuntimeError(f"无法读取放行文件，拒绝继续: {path}") from exc
    return {
        "policy": PUBLICATION_POLICY,
        "commit": commit,
        "worktree_dirty": bool(entries),
        "dirty_paths": sorted({path for _, path in entries}),
        "allowed_paths_sha256": dict(sorted(allowed.items())),
        "blocking_paths": sorted(blocked),
    }


def publication_git_state(project_root: Path) -> tuple[str, bool]:
    state = publication_worktree_status(project_root)
    return str(state["commit"]), bool(state["blocking_paths"])


def publication_block_message(project_root: Path) -> str:
    state = publication_worktree_status(project_root)
    return ("存在生产相关或尚未分类的 Git 改动，拒绝四源采集/发布；"
            "请先审阅并提交或隔离以下文件（不会自动提交/丢弃）：\n  - "
            + "\n  - ".join(state["blocking_paths"]))


def publication_git_metadata(project_root: Path, expected_commit: str) -> dict[str, object]:
    state = publication_worktree_status(project_root)
    if state["blocking_paths"]:
        raise RuntimeError(publication_block_message(project_root))
    if state["commit"] != expected_commit:
        raise RuntimeError("Git 提交在四源步骤执行期间发生变化，拒绝继续")
    return {"git_dirty": state["worktree_dirty"],
            "git_dirty_scope": PUBLICATION_POLICY, "git_worktree": state}


def publication_git_approved(payload: dict) -> bool:
    if payload.get("git_dirty") is False:
        return True
    return (payload.get("git_dirty") is True
            and payload.get("git_dirty_scope") == PUBLICATION_POLICY
            and isinstance(payload.get("git_worktree"), dict)
            and payload["git_worktree"].get("blocking_paths") == [])


def validate_publication_git_metadata(config: dict, manifest: dict) -> None:
    """Legacy clean-tree runs remain valid; classified evidence must agree."""
    keys = ("git_dirty_scope", "git_worktree")
    if not any(key in value for value in (config, manifest) for key in keys):
        if any(value.get("git_dirty") is not False for value in (config, manifest)):
            raise RuntimeError("旧清单要求干净 Git；未分类 dirty 运行不得发布")
        return
    if any(key not in value for value in (config, manifest) for key in keys):
        raise RuntimeError("四源 Git 分类证据缺失")
    if any(config[key] != manifest[key] for key in keys):
        raise RuntimeError("run.json 与 manifest.json 的 Git 分类证据不一致")
    state = config["git_worktree"]
    if (config["git_dirty_scope"] != PUBLICATION_POLICY or not isinstance(state, dict)
            or state.get("policy") != PUBLICATION_POLICY
            or state.get("commit") != config.get("git_commit")
            or state.get("blocking_paths") != []):
        raise RuntimeError("四源 Git 分类证据不满足发布要求")
    paths = state.get("dirty_paths")
    hashes = state.get("allowed_paths_sha256")
    if (not isinstance(paths, list) or not isinstance(hashes, dict)
            or any(not isinstance(path, str) for path in paths)
            or len(paths) != len(set(paths)) or set(paths) != set(hashes)
            or state.get("worktree_dirty") is not bool(paths)
            or any(value.get("git_dirty") is not bool(paths) for value in (config, manifest))
            or any(not non_code_output(path) for path in paths)
            or any(not isinstance(value, str) or len(value) != 64
                   or any(c not in "0123456789abcdef" for c in value)
                   for value in hashes.values())):
        raise RuntimeError("四源 Git 放行文件或哈希证据无效")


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
