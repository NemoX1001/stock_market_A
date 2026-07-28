"""Restore a custom-format backup into a new, isolated PostgreSQL test database."""

from __future__ import annotations

import argparse
import re
import subprocess
from datetime import datetime
from pathlib import Path

from backup_database import postgres_environment
from runtime import PROJECT_ROOT


def validate_target_database(target: str, source: str) -> str:
    pattern = rf"{re.escape(source)}_restore_test_\d{{8}}(?:_\d{{6}})?"
    if not re.fullmatch(pattern, target):
        raise ValueError(
            "测试库名不符合安全格式；应为 "
            f"{source}_restore_test_YYYYMMDD 或追加 _HHMMSS"
        )
    if target == source:
        raise ValueError("测试库不能与生产库同名")
    return target


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="将 PostgreSQL 自定义格式备份恢复到全新的隔离测试库并执行只读验收"
    )
    parser.add_argument("backup_file", type=Path, help="pg_dump 自定义格式备份文件")
    parser.add_argument(
        "--database",
        help="测试库名；默认使用 stock_db_restore_test_YYYYMMDD_HHMMSS 格式",
    )
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=4)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    backup_file = args.backup_file.expanduser().resolve()
    if not backup_file.is_file():
        raise FileNotFoundError(f"备份文件不存在: {backup_file}")

    env = postgres_environment()
    source_database = env["PGDATABASE"]
    default_target = (
        f"{source_database}_restore_test_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    )
    target_database = validate_target_database(
        args.database or default_target, source_database
    )

    subprocess.run(
        ["pg_restore", "--list", str(backup_file)],
        check=True,
        stdout=subprocess.DEVNULL,
    )

    admin_env = {**env, "PGDATABASE": "postgres"}
    subprocess.run(
        [
            "createdb",
            "--maintenance-db=postgres",
            f"--owner={env['PGUSER']}",
            target_database,
        ],
        check=True,
        env=admin_env,
    )

    restore_env = {**env, "PGDATABASE": target_database}
    try:
        subprocess.run(
            [
                "pg_restore",
                f"--dbname={target_database}",
                f"--jobs={args.jobs}",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                str(backup_file),
            ],
            check=True,
            env=restore_env,
        )
        subprocess.run(
            [
                "psql",
                "--no-psqlrc",
                f"--file={PROJECT_ROOT / 'sql' / 'verify_restore.sql'}",
            ],
            check=True,
            env=restore_env,
        )
    except subprocess.CalledProcessError:
        print(
            f"恢复或验收失败；测试库 {target_database} 已保留，便于排查。",
            flush=True,
        )
        raise

    print(f"恢复演练完成：{target_database}")
    print("测试库已保留；确认不再需要后再人工删除。")


if __name__ == "__main__":
    main()
