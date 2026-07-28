"""Update one financial-report period without exposing partial results."""

from __future__ import annotations

import sys
import time
from datetime import datetime

import pandas as pd
from sqlalchemy import inspect, text

from runtime import concat_frames, get_engine, get_tushare_pro, validate_trade_date


pro = get_tushare_pro()
engine = get_engine()


def get_latest_period(now: datetime | None = None) -> str:
    now = now or datetime.now()
    if now.month <= 4:
        return f"{now.year - 1}1231"
    if now.month <= 8:
        return f"{now.year}0331"
    if now.month <= 10:
        return f"{now.year}0630"
    return f"{now.year}0930"


def get_all_stocks() -> list[str]:
    with engine.connect() as conn:
        frame = pd.read_sql(text("SELECT ts_code FROM stock_basic ORDER BY ts_code"), conn)
    if frame.empty:
        raise RuntimeError("stock_basic 为空，无法更新财务指标")
    return frame["ts_code"].tolist()


def update_financial_indicator(period: str | None = None) -> None:
    period = validate_trade_date(period or get_latest_period())
    print(f"🚀 [财报更新] 正在完整下载 {period} 财报数据...")

    all_codes = get_all_stocks()
    batch_size = 100
    frames = []
    for i in range(0, len(all_codes), batch_size):
        batch = all_codes[i : i + batch_size]
        # 不限定 fields：现有 fina_indicator 保存了 Tushare 的完整指标集。
        # 只抓少数字段后整期替换会把 profit_dedt 等百余个字段清空。
        frame = pro.fina_indicator(ts_code=",".join(batch), period=period)
        if not frame.empty:
            frames.append(frame)
        print(f"   进度: {i + len(batch)}/{len(all_codes)} (本批 {len(frame)} 条)")
        time.sleep(0.3)

    result = concat_frames(frames)
    if result.empty:
        print(f"ℹ️ {period} 尚无已披露财报，不修改 fina_indicator")
        return
    required = {
        "ts_code", "ann_date", "end_date", "eps", "roe", "gross_margin",
        "profit_dedt", "netprofit_yoy", "tr_yoy", "debt_to_assets",
    }
    missing_required = sorted(required - set(result.columns))
    if missing_required:
        raise RuntimeError(f"财务接口缺少关键字段，拒绝覆盖: {missing_required}")
    result = result.sort_values("ann_date").drop_duplicates(
        subset=["ts_code", "end_date"], keep="last"
    )

    table_columns = [column["name"] for column in inspect(engine).get_columns("fina_indicator")]
    with engine.connect() as conn:
        existing = pd.read_sql(
            text("SELECT * FROM fina_indicator WHERE end_date = :period"),
            conn,
            params={"period": period},
        )

    # 远端返回优先；接口未返回的旧列/旧记录继续保留，避免部分披露时丢数据。
    keys = ["ts_code", "end_date"]
    result = result[[column for column in result.columns if column in table_columns]]
    result = result.set_index(keys)
    if not existing.empty:
        existing = existing.sort_values("ann_date").drop_duplicates(keys, keep="last")
        result = result.combine_first(existing.set_index(keys))
    result = result.reset_index().reindex(columns=table_columns)
    result = result.where(pd.notnull(result), None)

    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM fina_indicator WHERE end_date = :period"),
            {"period": period},
        )
        result.to_sql(
            "fina_indicator",
            conn,
            index=False,
            if_exists="append",
            method="multi",
            chunksize=1000,
        )
    print(f"✅ {period} 更新完成，共 {len(result)} 条财务数据。")


if __name__ == "__main__":
    update_financial_indicator(sys.argv[1] if len(sys.argv) > 1 else None)
