"""Create and verify a credential-safe PostgreSQL custom-format backup."""

from __future__ import annotations

import hashlib
import os
import subprocess
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from runtime import PROJECT_ROOT, required_setting


def postgres_environment() -> dict[str, str]:
    url = make_url(required_setting("STOCK_DB_URL"))
    if not url.drivername.startswith("postgresql"):
        raise RuntimeError(f"备份仅支持 PostgreSQL，当前驱动: {url.drivername}")

    values = {
        "PGHOST": url.host,
        "PGPORT": str(url.port or 5432),
        "PGUSER": url.username,
        "PGPASSWORD": url.password,
        "PGDATABASE": url.database,
    }
    if any(value is None for value in values.values()):
        raise RuntimeError("STOCK_DB_URL 缺少主机、用户、密码或数据库名")
    return {**os.environ, **values}  # type: ignore[arg-type]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    backup_dir = PROJECT_ROOT / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_file = backup_dir / f"stock_db_before_integrity_{stamp}.dump"
    env = postgres_environment()

    subprocess.run(
        ["pg_dump", "--format=custom", "--compress=6", f"--file={backup_file}"],
        check=True,
        env=env,
    )
    subprocess.run(
        ["pg_restore", "--list", str(backup_file)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    os.chmod(backup_file, 0o600)
    checksum_file = Path(f"{backup_file}.sha256")
    checksum_file.write_text(f"{sha256(backup_file)}  {backup_file.name}\n", encoding="utf-8")
    os.chmod(checksum_file, 0o600)

    print(f"备份完成并通过目录校验：{backup_file}")
    print(f"校验文件：{checksum_file}")


if __name__ == "__main__":
    main()
