"""Back up an original strategy_picks date range before versioned publication."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from runtime import PROJECT_ROOT, get_engine, validate_trade_date


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="备份原 strategy_picks 日期区间")
    parser.add_argument("start_date")
    parser.add_argument("end_date")
    args = parser.parse_args()
    start_date = validate_trade_date(args.start_date)
    end_date = validate_trade_date(args.end_date)
    if start_date > end_date:
        raise ValueError("开始日期不能晚于结束日期")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = PROJECT_ROOT / "backups" / f"strategy_picks_{start_date}_{end_date}_{stamp}"
    output_dir.mkdir(parents=True, exist_ok=False)
    os.chmod(output_dir, 0o700)
    data_path = output_dir / "strategy_picks.csv.gz"
    partial_path = output_dir / "strategy_picks.csv.gz.part"

    engine = get_engine()
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        copy_sql = cursor.mogrify(
            """
            COPY (
                SELECT trade_date, strategy_name, ts_code, stock_name, buy_price
                FROM strategy_picks
                WHERE trade_date BETWEEN %s AND %s
                ORDER BY trade_date, strategy_name, ts_code
            ) TO STDOUT WITH (FORMAT CSV, HEADER TRUE)
            """,
            (start_date, end_date),
        ).decode("utf-8")
        with gzip.open(partial_path, "wt", encoding="utf-8", newline="") as stream:
            cursor.copy_expert(copy_sql, stream)
        cursor.close()
        raw.rollback()
    except Exception:
        partial_path.unlink(missing_ok=True)
        raise
    finally:
        raw.close()
        engine.dispose()

    partial_path.replace(data_path)
    os.chmod(data_path, 0o600)
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT count(*), count(DISTINCT trade_date), min(trade_date), max(trade_date)
                FROM strategy_picks WHERE trade_date BETWEEN :start_date AND :end_date
                """
            ),
            {"start_date": start_date, "end_date": end_date},
        ).one()
        database = conn.execute(text("SELECT current_database()" )).scalar_one()
    engine.dispose()
    manifest = {
        "created_at": datetime.now().astimezone().isoformat(),
        "database": database,
        "start_date": start_date,
        "end_date": end_date,
        "row_count": int(row[0]),
        "trade_date_count": int(row[1]),
        "min_trade_date": str(row[2]),
        "max_trade_date": str(row[3]),
        "file": data_path.name,
        "sha256": sha256(data_path),
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o600)
    print(f"策略原表备份完成：{output_dir}")
    print(f"  {manifest['row_count']} 行 / {manifest['trade_date_count']} 个交易日")


if __name__ == "__main__":
    main()
