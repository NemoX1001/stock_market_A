"""Download and atomically persist one complete daily market-data partition."""

from __future__ import annotations

import sys
import time

import pandas as pd
from business_rules import at_price_limit, require_previous_partition

from runtime import (
    concat_frames,
    deduplicate_exact_rows,
    get_engine,
    get_tushare_pro,
    latest_open_trade_date,
    replace_trade_date_rows_on_connection,
    validate_trade_date,
)


pro = get_tushare_pro()
engine = get_engine()


def _fetch_moneyflow(date: str) -> pd.DataFrame:
    basics = pro.stock_basic(exchange="", list_status="L", fields="ts_code")
    if basics.empty:
        raise RuntimeError("无法取得上市股票列表，资金流下载终止")

    all_codes = basics["ts_code"].tolist()
    batch_size = 1000
    frames = []
    for i in range(0, len(all_codes), batch_size):
        batch_codes = all_codes[i : i + batch_size]
        sub_df = pro.moneyflow(trade_date=date, ts_code=",".join(batch_codes))
        if not sub_df.empty:
            frames.append(sub_df)
        print(
            f"      ..已处理: {min(i + batch_size, len(all_codes))}/{len(all_codes)} "
            f"(本批 {len(sub_df)} 条)"
        )
        time.sleep(0.3)
    return concat_frames(frames)


def update_daily_data(date: str | None = None) -> None:
    date = validate_trade_date(date) if date else latest_open_trade_date(pro)
    with engine.connect() as conn:
        require_previous_partition(conn, date)
    print(f"🚀 正在完整下载并更新 {date} 的日数据...")

    print("   ⬇️  下载日线行情、复权因子与涨跌停价格...")
    daily = pro.daily(trade_date=date)
    adj_factor = pro.adj_factor(trade_date=date)
    limits = pro.stk_limit(trade_date=date)
    if daily.empty:
        raise RuntimeError(f"{date} 无日线行情，拒绝覆盖数据库")
    if limits.empty:
        raise RuntimeError(f"{date} 无涨跌停价格，拒绝生成不完整行情")
    if adj_factor.empty:
        raise RuntimeError(f"{date} 无复权因子，拒绝生成不完整行情")
    daily = pd.merge(
        daily,
        adj_factor[["ts_code", "adj_factor"]],
        on="ts_code",
        how="left",
        validate="one_to_one",
    )
    daily = pd.merge(
        daily,
        limits[["ts_code", "up_limit", "down_limit"]],
        on="ts_code",
        how="left",
        validate="one_to_one",
    )
    required_columns = ["adj_factor", "up_limit", "down_limit"]
    if daily[required_columns].isna().any().any():
        missing = daily[required_columns].isna().sum().to_dict()
        raise RuntimeError(f"行情附属字段不完整，拒绝入库: {missing}")
    daily["is_limit"] = [at_price_limit(c, u) for c, u in zip(daily['close'], daily['up_limit'])]
    daily["limit_times"] = 0

    print("   ⬇️  下载资金流向...")
    moneyflow = _fetch_moneyflow(date)
    if moneyflow.empty:
        raise RuntimeError(f"{date} 资金流为空，拒绝覆盖数据库")

    print("   ⬇️  下载龙虎榜汇总与席位明细...")
    top_list = pro.top_list(trade_date=date)
    if not top_list.empty:
        top_list = top_list.rename(
            columns={"pct_change": "p_change", "net": "net_buy", "net_amount": "net_buy"}
        )
        for column in ["p_change", "net_buy", "amount", "reason"]:
            if column not in top_list.columns:
                top_list[column] = None
        top_list = top_list[
            ["trade_date", "ts_code", "name", "p_change", "amount", "net_buy", "reason"]
        ]
        top_list = deduplicate_exact_rows(top_list)
    top_detail = pro.top_inst(trade_date=date)

    print("   ⬇️  下载主要指数...")
    index_frames = []
    for code in ["000001.SH", "399001.SZ", "399006.SZ", "000688.SH", "899050.BJ"]:
        frame = pro.index_daily(ts_code=code, trade_date=date)
        if not frame.empty:
            index_frames.append(frame)
    index_daily = concat_frames(index_frames)
    if index_daily.empty:
        raise RuntimeError(f"{date} 指数行情为空，拒绝覆盖数据库")

    # Each table partition is internally atomic. All remote data is fetched before
    # the first database mutation, so an API failure cannot erase existing data.
    with engine.begin() as conn:
        replace_trade_date_rows_on_connection(conn, "daily_price", date, daily)
        replace_trade_date_rows_on_connection(conn, "stock_moneyflow", date, moneyflow)
        replace_trade_date_rows_on_connection(conn, "top_list", date, top_list)
        replace_trade_date_rows_on_connection(conn, "top_list_detail", date, top_detail)
        replace_trade_date_rows_on_connection(conn, "index_daily", date, index_daily)

    print(
        "🏁 数据更新完成: "
        f"行情 {len(daily)} / 资金流 {len(moneyflow)} / "
        f"龙虎榜 {len(top_list)} / 席位 {len(top_detail)} / 指数 {len(index_daily)}"
    )


if __name__ == "__main__":
    update_daily_data(sys.argv[1] if len(sys.argv) > 1 else None)
