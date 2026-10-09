"""Update one financial-report period without exposing partial results."""

from __future__ import annotations

import argparse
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


def _publish_period(period: str, result: pd.DataFrame) -> None:
    period = validate_trade_date(period)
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

    table_columns = [
        column["name"]
        for column in inspect(engine).get_columns("fina_indicator")
    ]
    with engine.connect() as conn:
        existing = pd.read_sql(
            text("SELECT * FROM fina_indicator WHERE end_date = :period"),
            conn,
            params={"period": period},
        )

    # 远端返回优先；接口未返回的旧列/旧记录继续保留，避免部分披露时丢数据。
    keys = ["ts_code", "end_date"]
    result = result[
        [column for column in result.columns if column in table_columns]
    ]
    result = result.set_index(keys)
    if not existing.empty:
        existing = existing.sort_values("ann_date").drop_duplicates(
            keys, keep="last",
        )
        result = result.combine_first(existing.set_index(keys))
    result = result.reset_index().reindex(columns=table_columns)
    result = result.where(pd.notnull(result), None)

    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM fina_indicator WHERE end_date = :period"),
            {"period": period},
        )
        result.to_sql(
            "fina_indicator", conn, index=False, if_exists="append",
            method="multi", chunksize=1000,
        )
    print(f"✅ {period} 更新完成，共 {len(result)} 条财务数据。")


def update_financial_indicator(
    period: str | None = None, *, full: bool = False,
    announcement_date: str | None = None,
) -> None:
    explicit_period = period is not None
    period = validate_trade_date(period or get_latest_period())
    if full or explicit_period:
        print(f"🚀 [财报更新] 正在完整下载 {period} 财报数据...")
        frames = []
        all_codes = get_all_stocks()
        batch_size = 1  # The ordinary endpoint accepts one stock per request.
        for i in range(0, len(all_codes), batch_size):
            batch = all_codes[i : i + batch_size]
            frame = pro.fina_indicator(
                ts_code=",".join(batch), period=period,
            )
            if not frame.empty:
                frames.append(frame)
            print(
                f"   进度: {i + len(batch)}/{len(all_codes)} "
                f"(本批 {len(frame)} 条)"
            )
            time.sleep(0.3)
        result = concat_frames(frames)
        if result.empty:
            print(f"ℹ️ {period} 尚无已披露财报，不修改 fina_indicator")
            return
        _publish_period(period, result)
        return

    ann_date = validate_trade_date(
        announcement_date or datetime.now().strftime("%Y%m%d")
    )
    print(f"🔎 [财报更新] 增量检查公告日 {ann_date}...")
    # Cross-stock announcement queries require the VIP endpoint. Do not silently
    # fall back to an unbounded all-stock scan or interpret a permission error
    # as an empty disclosure day.
    frames = []
    offset = 0
    for _ in range(100):
        frame = pro.fina_indicator_vip(ann_date=ann_date, limit=100, offset=offset)
        if frame.empty:
            break
        if "ann_date" not in frame or not frame["ann_date"].astype(str).eq(ann_date).all():
            raise RuntimeError("财务接口返回公告日期不匹配，拒绝入库")
        if frames and frame.equals(frames[-1]):
            raise RuntimeError("财务接口分页重复，拒绝发布不完整数据")
        frames.append(frame)
        if len(frame) < 100:
            break
        offset += len(frame)
        time.sleep(0.3)
    else:
        raise RuntimeError("财务分页超过请求预算，拒绝发布不完整数据")
    frame = concat_frames(frames)
    if frame.empty:
        print(f"ℹ️ 公告日 {ann_date} 无新增披露，不修改 fina_indicator")
        return
    if "end_date" not in frame.columns:
        raise RuntimeError("财务接口缺少关键字段，拒绝覆盖: ['end_date']")
    frame = frame.copy()
    frame["end_date"] = (
        frame["end_date"].astype(str).str.replace(r"\.0$", "", regex=True)
    )
    for disclosed_period, rows in frame.groupby("end_date", sort=True):
        _publish_period(validate_trade_date(disclosed_period), rows.copy())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("period", nargs="?", help="财报期间 YYYYMMDD")
    parser.add_argument(
        "--full", action="store_true", help="强制按股票批次完整刷新",
    )
    parser.add_argument("--announcement-date", help="增量公告日 YYYYMMDD")
    args = parser.parse_args()
    update_financial_indicator(
        args.period, full=args.full, announcement_date=args.announcement_date,
    )
