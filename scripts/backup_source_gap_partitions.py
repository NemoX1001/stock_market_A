"""Back up the exact partitions targeted by the historical source-gap repair."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import bindparam, text

from runtime import PROJECT_ROOT, get_engine


TARGETS = {
    "daily_basic": (
        "20260202",
        "20260327",
        "20260410",
        "20260612",
        "20260618",
        "20260717",
    ),
    "stock_moneyflow": ("20260703",),
    "index_daily": ("20260703",),
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    backup_root = PROJECT_ROOT / "backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    final_dir = backup_root / f"source_gap_repair_{stamp}"
    temporary_dir = Path(
        tempfile.mkdtemp(prefix=".source_gap_repair_", dir=backup_root)
    )
    os.chmod(temporary_dir, 0o700)

    manifest = {
        "created_at": datetime.now().astimezone().isoformat(),
        "database": None,
        "targets": {},
    }
    engine = get_engine()
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            manifest["database"] = conn.execute(
                text("SELECT current_database()")
            ).scalar_one()

            for table_name, dates in TARGETS.items():
                statement = text(
                    f"SELECT * FROM {table_name} "
                    "WHERE trade_date IN :dates ORDER BY trade_date, ts_code"
                ).bindparams(bindparam("dates", expanding=True))
                frame = pd.read_sql(statement, conn, params={"dates": dates})
                output = temporary_dir / f"{table_name}.csv.gz"
                with gzip.open(output, "wt", encoding="utf-8", newline="") as stream:
                    frame.to_csv(stream, index=False)
                os.chmod(output, 0o600)
                manifest["targets"][table_name] = {
                    "dates": list(dates),
                    "row_count": int(len(frame)),
                    "file": output.name,
                    "sha256": sha256(output),
                }
            transaction.rollback()

        manifest_path = temporary_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        temporary_dir.replace(final_dir)
        print(f"定向备份完成：{final_dir}")
        for table_name, details in manifest["targets"].items():
            print(f"  {table_name}: {details['row_count']} 行")
    except Exception:
        for path in temporary_dir.glob("*"):
            path.unlink(missing_ok=True)
        temporary_dir.rmdir()
        raise
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
