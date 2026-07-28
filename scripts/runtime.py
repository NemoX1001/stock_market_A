"""Shared runtime helpers for the daily stock-data pipeline."""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

import pandas as pd
import tushare as ts
from sqlalchemy import Connection, Engine, create_engine, text


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_env_file(path: Path = ENV_FILE) -> None:
    """Load simple KEY=VALUE entries without overwriting process variables."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            os.environ.setdefault(key, value)


def required_setting(name: str) -> str:
    load_env_file()
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(
            f"缺少配置 {name}。请复制 .env.example 为 .env 后填写，并确保 .env 不进入版本库。"
        )
    return value


def get_engine() -> Engine:
    return create_engine(required_setting("STOCK_DB_URL"), pool_pre_ping=True)


def get_tushare_pro():
    token = required_setting("TUSHARE_TOKEN")
    ts.set_token(token)
    return ts.pro_api()


def validate_trade_date(value: str) -> str:
    try:
        datetime.strptime(value, "%Y%m%d")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"交易日期必须为 YYYYMMDD，收到: {value!r}") from exc
    return value


def latest_open_trade_date(pro, now: datetime | None = None) -> str:
    """Resolve the latest completed A-share trading day through Tushare's calendar."""
    now = now or datetime.now()
    cutoff = now if now.hour >= 16 else now - timedelta(days=1)
    end_date = cutoff.strftime("%Y%m%d")
    start_date = (cutoff - timedelta(days=20)).strftime("%Y%m%d")
    calendar = pro.trade_cal(
        exchange="SSE", start_date=start_date, end_date=end_date, is_open="1"
    )
    if calendar.empty:
        raise RuntimeError(f"无法从交易日历确定 {end_date} 之前的最近交易日")
    return validate_trade_date(str(calendar["cal_date"].max()))


def latest_stored_trade_date(engine: Engine) -> str:
    with engine.connect() as conn:
        value = conn.execute(text("SELECT MAX(trade_date) FROM daily_price")).scalar()
    if not value:
        raise RuntimeError("daily_price 为空，无法确定最近交易日")
    return validate_trade_date(str(value))


def replace_trade_date_rows(
    engine: Engine,
    table_name: str,
    trade_date: str,
    frame: pd.DataFrame,
    *,
    chunksize: int = 2000,
) -> None:
    """Atomically replace one trade_date partition in an existing table."""
    with engine.begin() as conn:
        replace_trade_date_rows_on_connection(
            conn, table_name, trade_date, frame, chunksize=chunksize
        )


def replace_trade_date_rows_on_connection(
    conn: Connection,
    table_name: str,
    trade_date: str,
    frame: pd.DataFrame,
    *,
    chunksize: int = 2000,
) -> None:
    """Replace one partition using the caller's transaction."""
    if not _IDENTIFIER.fullmatch(table_name):
        raise ValueError(f"非法表名: {table_name!r}")
    validate_trade_date(trade_date)
    conn.execute(
        text(f"DELETE FROM {table_name} WHERE trade_date = :trade_date"),
        {"trade_date": trade_date},
    )
    if not frame.empty:
        frame.to_sql(
            table_name,
            conn,
            index=False,
            if_exists="append",
            method="multi",
            chunksize=chunksize,
        )


def concat_frames(frames: Iterable[pd.DataFrame]) -> pd.DataFrame:
    non_empty = [frame for frame in frames if frame is not None and not frame.empty]
    return pd.concat(non_empty, ignore_index=True) if non_empty else pd.DataFrame()


def deduplicate_exact_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Remove only rows whose values are identical across every column."""
    return frame.drop_duplicates().reset_index(drop=True)
