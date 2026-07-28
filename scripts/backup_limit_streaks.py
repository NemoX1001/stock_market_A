"""Back up limit-state columns for a date range before a streak rebuild."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import os
from datetime import datetime
from pathlib import Path

from runtime import PROJECT_ROOT, get_engine, validate_trade_date


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="备份指定日期范围的 is_limit 和 limit_times，供历史连板重算回滚"
    )
    parser.add_argument("start_date", help="开始日期 YYYYMMDD")
    parser.add_argument("end_date", help="结束日期 YYYYMMDD")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    start_date = validate_trade_date(args.start_date)
    end_date = validate_trade_date(args.end_date)
    if start_date > end_date:
        raise ValueError("开始日期不能晚于结束日期")

    backup_dir = PROJECT_ROOT / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_file = backup_dir / (
        f"limit_streaks_{start_date}_{end_date}_{stamp}.csv.gz"
    )
    partial_file = Path(f"{backup_file}.part")

    engine = get_engine()
    raw_connection = engine.raw_connection()
    try:
        cursor = raw_connection.cursor()
        copy_sql = cursor.mogrify(
            """
            COPY (
                SELECT ts_code, trade_date, close, up_limit, is_limit, limit_times
                FROM daily_price
                WHERE trade_date BETWEEN %s AND %s
                ORDER BY trade_date, ts_code
            ) TO STDOUT WITH (FORMAT CSV, HEADER TRUE)
            """,
            (start_date, end_date),
        ).decode("utf-8")
        with gzip.open(partial_file, "wt", encoding="utf-8", newline="") as stream:
            cursor.copy_expert(copy_sql, stream)
        cursor.close()
    except Exception:
        if partial_file.exists():
            partial_file.unlink()
        raise
    finally:
        raw_connection.rollback()
        raw_connection.close()
        engine.dispose()

    partial_file.replace(backup_file)
    os.chmod(backup_file, 0o600)
    checksum_file = Path(f"{backup_file}.sha256")
    checksum_file.write_text(
        f"{sha256(backup_file)}  {backup_file.name}\n", encoding="utf-8"
    )
    os.chmod(checksum_file, 0o600)

    print(f"连板字段备份完成：{backup_file}")
    print(f"SHA-256：{checksum_file}")


if __name__ == "__main__":
    main()
