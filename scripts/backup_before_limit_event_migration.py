"""Create a schema-only backup before the additive limit-event migration."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterable

from sqlalchemy import text

from backup_database import postgres_environment
from runtime import PROJECT_ROOT, get_engine


TARGET_TABLES = (
    "limit_event_ingest_runs",
    "limit_event_partitions",
    "raw_limit_list_d",
    "raw_kpl_list",
    "raw_kpl_concept_cons",
    "raw_stk_auction",
)
SCRIPT_PATH = Path(__file__).resolve()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_targets_absent(existing_tables: Iterable[str]) -> None:
    unexpected = sorted(set(existing_tables) & set(TARGET_TABLES))
    if unexpected:
        raise RuntimeError(
            "阶段 B 目标表已经存在，不能把当前状态标记为迁移前备份: "
            + ", ".join(unexpected)
        )


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip())
    return commit, dirty


def main() -> None:
    previous_umask = os.umask(0o077)
    backup_root = PROJECT_ROOT / "backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    final_dir = backup_root / f"before_limit_event_schema_{stamp}"
    temporary_dir = Path(
        tempfile.mkdtemp(prefix=".before_limit_event_schema_", dir=backup_root)
    )
    schema_path = temporary_dir / "schema_before.dump"
    checksum_path = temporary_dir / "schema_before.dump.sha256"
    manifest_path = temporary_dir / "manifest.json"
    started_at = datetime.now().astimezone()

    engine = None
    try:
        engine = get_engine()
        with engine.connect() as conn:
            transaction = conn.begin()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            read_only = str(
                conn.execute(text("SHOW transaction_read_only")).scalar_one()
            )
            if read_only != "on":
                raise RuntimeError(
                    f"数据库事务未进入只读状态: transaction_read_only={read_only}"
                )
            database_row = conn.execute(text("""
                SELECT current_database(), current_user,
                       current_setting('server_version'),
                       count(*)
                FROM pg_catalog.pg_tables
                WHERE schemaname = 'public'
                GROUP BY current_database(), current_user,
                         current_setting('server_version')
            """)).one()
            existing_tables = list(conn.execute(text("""
                SELECT tablename
                FROM pg_catalog.pg_tables
                WHERE schemaname = 'public'
                ORDER BY tablename
            """)).scalars())
            ensure_targets_absent(existing_tables)
            transaction.rollback()

        commit, dirty = git_state()
        if dirty:
            raise RuntimeError("工作树不干净，拒绝生成无法精确追溯的迁移前备份")
        env = postgres_environment()
        subprocess.run(
            [
                "pg_dump", "--schema-only", "--format=custom", "--compress=6",
                f"--file={schema_path}",
            ],
            check=True,
            env=env,
        )
        restore_list = subprocess.run(
            ["pg_restore", "--list", str(schema_path)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        if not restore_list.strip():
            raise RuntimeError("pg_restore --list 未返回目录，结构备份不可验收")

        backup_sha = sha256(schema_path)
        checksum_path.write_text(
            f"{backup_sha}  {schema_path.name}\n", encoding="utf-8"
        )
        manifest = {
            "backup_type": "pre_limit_event_migration_schema_only",
            "created_at": datetime.now().astimezone().isoformat(),
            "started_at": started_at.isoformat(),
            "database": str(database_row[0]),
            "database_user": str(database_row[1]),
            "server_version": str(database_row[2]),
            "public_table_count": int(database_row[3]),
            "transaction_read_only": read_only,
            "target_tables_required_absent": list(TARGET_TABLES),
            "target_tables_found": [],
            "git_commit": commit,
            "git_dirty": dirty,
            "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
            "script_sha256": sha256(SCRIPT_PATH),
            "backup_file": schema_path.name,
            "backup_sha256": backup_sha,
            "pg_restore_list_entry_count": len(restore_list.splitlines()),
            "contains_table_data": False,
            "database_rows_modified": 0,
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        for path in (schema_path, checksum_path, manifest_path):
            os.chmod(path, 0o600)
        temporary_dir.replace(final_dir)
        print(f"迁移前结构备份完成：{final_dir}")
        print(f"  数据库：{manifest['database']}")
        print(f"  public 表：{manifest['public_table_count']}")
        print(f"  SHA-256：{manifest['backup_sha256']}")
        print("  数据库写入：0 行")
    except Exception:
        if temporary_dir.exists():
            shutil.rmtree(temporary_dir)
        raise
    finally:
        if engine is not None:
            engine.dispose()
        os.umask(previous_umask)


if __name__ == "__main__":
    main()
