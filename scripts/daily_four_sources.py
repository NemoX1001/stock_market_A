"""四源发布链：limit_list_d / kpl_list / kpl_concept_cons / stk_auction 的
dry-run → prepare → backup → publish 一条链，供 run_daily.py 每晚一键执行。

安全属性与手工链路完全一致：
- 发布行数自动取自发布计划 JSON 的 raw_rows，publish 侧仍会与计划/暂存表逐项勾稽；
- 每张表 publish 是独立事务，失败自动回滚；
- dry-run/发布要求生产相关工作树干净，明确分类的非代码输出留痕放行；
- 同 HEAD 目录自动 resume；旧提交目录不冲突、仅提示可清理；
- 单源失败不阻断其余源；本模块不触碰数据库以外的任何状态。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import text

from limit_list_d_publication import engine_for_database
from runtime import PROJECT_ROOT
from git_repro import (
    PublicationWorktreeError, publication_worktree_status, publication_block_message,
)

FOUR_SOURCES: tuple[dict[str, str], ...] = (
    {"source": "limit_list_d", "raw_table": "raw_limit_list_d",
     "label": "limit_list_d 涨停明细"},
    {"source": "kpl_list", "raw_table": "raw_kpl_list",
     "label": "kpl_list 开盘啦板块列表"},
    {"source": "kpl_concept_cons", "raw_table": "raw_kpl_concept_cons",
     "label": "kpl_concept_cons 题材成分"},
    {"source": "stk_auction", "raw_table": "raw_stk_auction",
     "label": "stk_auction 集合竞价"},
)

_RAW_TABLE_BY_SOURCE = {item["source"]: item["raw_table"] for item in FOUR_SOURCES}
PLAN_GLOB = "{source}_publication_plan_{database}_*.json"
BACKUP_GLOB = "before_{source}_publish_{database}_{date}_{date}_*/manifest.json"
DRY_RUN_GLOB = "{source}_backfill_dry_run_{date}_{date}_*"


def script_name(kind: str, source: str) -> str:
    """四源链路脚本名映射（纯函数，供测试与文档核对）。"""
    if kind == "dry_run":
        return f"backfill_{source}_dry_run.py"
    if kind == "prepare":
        return f"prepare_{source}_publication.py"
    if kind == "backup":
        return f"backup_{source}_target.py"
    if kind == "publish":
        return f"publish_{source}.py"
    raise ValueError(f"未知链路环节: {kind!r}")


def raw_table_name(source: str) -> str:
    return _RAW_TABLE_BY_SOURCE[source]


def dry_run_args(source: str, trade_date: str,
                 resume_dir: Path | None = None) -> list[str]:
    """dry-run 参数：fresh 不带 --resume；已有同 HEAD 目录时续跑。"""
    args = [trade_date, trade_date]
    if resume_dir is not None:
        args += ["--resume", str(resume_dir)]
    return args


def prepare_args(source: str, run_dir: Path, database: str) -> list[str]:
    return [str(run_dir), "--target-database", database]


def backup_args(source: str, plan_path: Path) -> list[str]:
    return [str(plan_path)]


def publish_args(source: str, plan_path: Path, manifest_path: Path,
                 database: str, raw_rows: int) -> list[str]:
    return [str(plan_path), str(manifest_path), "--apply",
            "--confirm-target", database, "--confirm-rows", str(raw_rows)]


def expected_dry_run_dir(project_root: Path, source: str, trade_date: str,
                         commit_short: str) -> Path:
    return (project_root / "reports"
            / f"{source}_backfill_dry_run_{trade_date}_{trade_date}_{commit_short}")


def max_mtime(directory: Path, pattern: str) -> float:
    """现有匹配文件的最大 mtime（无匹配返回 -1）。"""
    best = -1.0
    for path in directory.glob(pattern):
        best = max(best, path.stat().st_mtime)
    return best


def newest_matching_file(directory: Path, pattern: str,
                         older_than: float) -> Path | None:
    """取 mtime 严格晚于 older_than 的最新匹配文件。

    阈值直接用既有文件的 mtime 最大值，避免墙钟与文件系统 mtime 的时钟偏移。
    """
    best: Path | None = None
    best_mtime = -1.0
    for path in sorted(directory.glob(pattern)):
        mtime = path.stat().st_mtime
        if mtime > older_than and mtime > best_mtime:
            best, best_mtime = path, mtime
    return best


def plan_raw_rows(plan_path: Path) -> int:
    return int(json.loads(plan_path.read_text(encoding="utf-8"))["raw_rows"])


def git_commit_short(project_root: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--short=12", "HEAD"],
        cwd=project_root, check=True, capture_output=True, text=True,
    )
    return result.stdout.strip()


def source_published(engine: Any, source: str, trade_date: str) -> bool:
    """幂等预检：当日 raw 表已有分区则跳过整条链。"""
    table = raw_table_name(source)
    with engine.connect() as conn:
        count = conn.execute(
            text(f"SELECT count(*) FROM {table} WHERE trade_date=:d"),
            {"d": trade_date},
        ).scalar_one()
    return int(count) > 0


def run_step(runner: Callable[[list[str], Path], None], script_path: Path,
             args: list[str], cwd: Path, description: str) -> bool:
    command = [sys.executable, str(script_path), *args]
    print(f"  🚀 {description}")
    try:
        runner(command, cwd)
    except subprocess.CalledProcessError:
        print(f"  ❌ {description}")
        return False
    print(f"  ✅ {description}")
    return True


def default_runner(command: list[str], cwd: Path) -> None:
    """默认执行器：直接透传子进程输出（与手工运行同款可见性）。"""
    state = publication_worktree_status(cwd)
    if state["blocking_paths"]:
        raise PublicationWorktreeError(publication_block_message(cwd), state)
    subprocess.run(command, cwd=cwd, check=True)


def run_source_chain(spec: dict[str, str], trade_date: str, database: str,
                     project_root: Path,
                     runner: Callable[[list[str], Path], None],
                     engine: Any) -> dict[str, Any]:
    """单源四步链。返回 {"source", "status": ok|skipped|failed, "detail"}。"""
    source = spec["source"]
    label = spec["label"]
    reports_dir = project_root / "reports"
    backups_dir = project_root / "backups"
    scripts_dir = project_root / "scripts"

    if source_published(engine, source, trade_date):
        return {"source": source, "status": "skipped",
                "detail": "当日已发布，跳过"}

    # ① dry-run（同 HEAD 目录自动 resume；旧提交目录命名带不同 commit，
    #    不会与新目录冲突，仅提示可清理）
    commit_short = git_commit_short(project_root)
    run_dir = expected_dry_run_dir(project_root, source, trade_date, commit_short)
    existing = sorted(reports_dir.glob(
        DRY_RUN_GLOB.format(source=source, date=trade_date)))
    stale = [p for p in existing if p != run_dir]
    if stale:
        print(f"  ⏳ 发现旧提交的 dry-run 目录（不影响本次，可稍后手动清理）: "
              f"{[p.name for p in stale]}")
    if run_dir.is_dir():
        args = dry_run_args(source, trade_date, resume_dir=run_dir)
        note = f"（resume {run_dir.name}）"
    else:
        args = dry_run_args(source, trade_date)
        note = ""
    if not run_step(runner, scripts_dir / script_name("dry_run", source),
                    args, project_root, f"{label} ① dry-run{note}"):
        return {"source": source, "status": "failed",
                "detail": "dry-run 失败；请查看上方子进程错误，未生成发布计划"}

    # ② prepare（只读计划，行数取自计划 JSON）
    plan_threshold = max_mtime(reports_dir, PLAN_GLOB.format(source=source, database=database))
    if not run_step(runner, scripts_dir / script_name("prepare", source),
                    prepare_args(source, run_dir, database), project_root,
                    f"{label} ② prepare（只读计划）"):
        return {"source": source, "status": "failed", "detail": "prepare 失败"}
    plan_path = newest_matching_file(
        reports_dir, PLAN_GLOB.format(source=source, database=database), older_than=plan_threshold)
    if plan_path is None:
        return {"source": source, "status": "failed",
                "detail": "prepare 后未找到发布计划 JSON"}

    # ③ backup（只读备份 manifest）
    backup_threshold = max_mtime(
        backups_dir, BACKUP_GLOB.format(source=source, date=trade_date, database=database))
    if not run_step(runner, scripts_dir / script_name("backup", source),
                    backup_args(source, plan_path), project_root,
                    f"{label} ③ backup（只读备份）"):
        return {"source": source, "status": "failed", "detail": "backup 失败"}
    manifest_path = newest_matching_file(
        backups_dir,
        BACKUP_GLOB.format(source=source, date=trade_date, database=database),
        older_than=backup_threshold)
    if manifest_path is None:
        return {"source": source, "status": "failed",
                "detail": "backup 后未找到 manifest"}

    # ④ publish（--apply + 计划行数勾稽；失败整事务回滚）
    raw_rows = plan_raw_rows(plan_path)
    if not run_step(runner, scripts_dir / script_name("publish", source),
                    publish_args(source, plan_path, manifest_path, database,
                                 raw_rows),
                    project_root, f"{label} ④ publish（{raw_rows} 行）"):
        return {"source": source, "status": "failed",
                "detail": "publish 失败（事务已回滚）"}
    return {"source": source, "status": "ok", "detail": f"发布 {raw_rows} 行"}


def _run_source_safe(spec, trade_date, database, root, runner, engine):
    try:
        return run_source_chain(
            spec, trade_date, database, root, runner, engine,
        )
    except PublicationWorktreeError as exc:
        return {"source": spec["source"], "status": "failed",
                "detail": str(exc), "retryable": False,
                "git_worktree": exc.state}
    except Exception as exc:
        return {
            "source": spec["source"],
            "status": "failed",
            "detail": f"{type(exc).__name__}: {exc}",
        }


def run_four_sources(trade_date: str, database: str = "stock_db", *,
                     project_root: Path | None = None,
                     runner: Callable[[list[str], Path], None] = default_runner,
                     engine: Any = None, kpl_retries: int = 0,
                     retry_delay_seconds: float = 0,
                     sleep: Callable[[float], None] = time.sleep,
                     ) -> list[dict[str, Any]]:
    """按序执行四源发布链；返回每源状态，单源失败不抛异常。"""
    if kpl_retries < 0 or retry_delay_seconds < 0:
        raise ValueError("重试次数和等待秒数不得为负")
    root = Path(project_root) if project_root is not None else PROJECT_ROOT
    engine = engine or engine_for_database(database)
    statuses = []
    for spec in FOUR_SOURCES:
        result = _run_source_safe(
            spec, trade_date, database, root, runner, engine,
        )
        if spec["source"] == "kpl_list":
            for attempt in range(1, kpl_retries + 1):
                if result["status"] != "failed":
                    break
                if result.get("retryable") is False:
                    break
                delay = retry_delay_seconds * attempt
                print(f"  ⏳ kpl_list 第 {attempt}/{kpl_retries} 次重试"
                      f"（等待 {delay:.0f} 秒）")
                if delay:
                    sleep(delay)
                result = _run_source_safe(
                    spec, trade_date, database, root, runner, engine,
                )
        statuses.append(result)
    return statuses
