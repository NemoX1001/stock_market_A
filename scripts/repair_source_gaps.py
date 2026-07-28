"""Fill only the audited historical source partitions that are currently empty."""

from __future__ import annotations

import argparse
import time

import pandas as pd
from sqlalchemy import bindparam, text

from backup_source_gap_partitions import TARGETS
from runtime import concat_frames, get_engine, get_tushare_pro


DAILY_BASIC_FIELDS = [
    "ts_code",
    "trade_date",
    "close",
    "turnover_rate",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "total_mv",
    "circ_mv",
]
MONEYFLOW_FIELDS = [
    "ts_code",
    "trade_date",
    "buy_sm_vol",
    "buy_sm_amount",
    "sell_sm_vol",
    "sell_sm_amount",
    "buy_md_vol",
    "buy_md_amount",
    "sell_md_vol",
    "sell_md_amount",
    "buy_lg_vol",
    "buy_lg_amount",
    "sell_lg_vol",
    "sell_lg_amount",
    "buy_elg_vol",
    "buy_elg_amount",
    "sell_elg_vol",
    "sell_elg_amount",
    "net_mf_vol",
    "net_mf_amount",
]
INDEX_FIELDS = [
    "ts_code",
    "trade_date",
    "close",
    "open",
    "high",
    "low",
    "pre_close",
    "change",
    "pct_chg",
    "vol",
    "amount",
]
INDEX_CODES = ("000001.SH", "399001.SZ", "399006.SZ", "000688.SH", "899050.BJ")


def validate_partition(
    frame: pd.DataFrame,
    *,
    table_name: str,
    trade_date: str,
    required_columns: list[str],
    minimum_rows: int,
) -> pd.DataFrame:
    missing_columns = sorted(set(required_columns) - set(frame.columns))
    if missing_columns:
        raise RuntimeError(f"{table_name}/{trade_date} 缺少字段: {missing_columns}")
    frame = frame[required_columns].copy()
    if len(frame) < minimum_rows:
        raise RuntimeError(
            f"{table_name}/{trade_date} 仅 {len(frame)} 行，低于安全阈值 {minimum_rows}"
        )
    if frame[["ts_code", "trade_date"]].isna().any().any():
        raise RuntimeError(f"{table_name}/{trade_date} 存在空业务键")
    actual_dates = set(frame["trade_date"].astype(str))
    if actual_dates != {trade_date}:
        raise RuntimeError(
            f"{table_name}/{trade_date} 返回了其他日期: {sorted(actual_dates)}"
        )
    duplicate_rows = int(frame.duplicated(["ts_code", "trade_date"]).sum())
    if duplicate_rows:
        raise RuntimeError(
            f"{table_name}/{trade_date} 存在 {duplicate_rows} 条重复业务键"
        )
    return frame.where(pd.notnull(frame), None)


def fetch_daily_basic(pro, trade_date: str, expected_price_rows: int) -> pd.DataFrame:
    frame = pro.daily_basic(
        ts_code="",
        trade_date=trade_date,
        fields=",".join(DAILY_BASIC_FIELDS),
    )
    return validate_partition(
        frame,
        table_name="daily_basic",
        trade_date=trade_date,
        required_columns=DAILY_BASIC_FIELDS,
        minimum_rows=max(1000, int(expected_price_rows * 0.85)),
    )


def fetch_moneyflow(
    pro, trade_date: str, stock_codes: list[str], expected_price_rows: int
) -> pd.DataFrame:
    frames = []
    batch_size = 1000
    for start in range(0, len(stock_codes), batch_size):
        batch = stock_codes[start : start + batch_size]
        frame = pro.moneyflow(trade_date=trade_date, ts_code=",".join(batch))
        if not frame.empty:
            frames.append(frame)
        print(
            f"      资金流 {min(start + batch_size, len(stock_codes))}/"
            f"{len(stock_codes)}，本批 {len(frame)} 行"
        )
        time.sleep(0.3)
    return validate_partition(
        concat_frames(frames),
        table_name="stock_moneyflow",
        trade_date=trade_date,
        required_columns=MONEYFLOW_FIELDS,
        minimum_rows=max(1000, int(expected_price_rows * 0.85)),
    )


def fetch_indices(pro, trade_date: str) -> pd.DataFrame:
    frames = []
    for code in INDEX_CODES:
        frame = pro.index_daily(ts_code=code, trade_date=trade_date)
        if not frame.empty:
            frames.append(frame)
    result = validate_partition(
        concat_frames(frames),
        table_name="index_daily",
        trade_date=trade_date,
        required_columns=INDEX_FIELDS,
        minimum_rows=len(INDEX_CODES),
    )
    actual_codes = set(result["ts_code"].astype(str))
    if actual_codes != set(INDEX_CODES):
        raise RuntimeError(
            f"index_daily/{trade_date} 指数不完整: {sorted(actual_codes)}"
        )
    return result


def partition_counts(conn, table_name: str, trade_dates: tuple[str, ...]) -> dict[str, int]:
    statement = text(
        f"SELECT trade_date, count(*) FROM {table_name} "
        "WHERE trade_date IN :trade_dates GROUP BY trade_date"
    ).bindparams(bindparam("trade_dates", expanding=True))
    counts = {trade_date: 0 for trade_date in trade_dates}
    counts.update(
        {
            str(trade_date): int(row_count)
            for trade_date, row_count in conn.execute(
                statement, {"trade_dates": trade_dates}
            )
        }
    )
    return counts


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="补齐已审计的 7 个历史日期源数据缺口；默认只下载校验"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="校验成功后在单一数据库事务中追加目标分区",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    engine = get_engine()
    pro = get_tushare_pro()
    expected_rows = {}
    stock_codes = []

    with engine.connect() as conn:
        all_dates = tuple(sorted({date for dates in TARGETS.values() for date in dates}))
        expected_rows = partition_counts(conn, "daily_price", all_dates)
        for trade_date, count in expected_rows.items():
            if count <= 0:
                raise RuntimeError(f"daily_price/{trade_date} 不存在，终止修复")
        for table_name, dates in TARGETS.items():
            for trade_date, count in partition_counts(conn, table_name, dates).items():
                if count:
                    raise RuntimeError(
                        f"{table_name}/{trade_date} 已有 {count} 行，拒绝覆盖"
                    )
        stock_codes = [
            str(value)
            for value in conn.execute(
                text(
                    "SELECT ts_code FROM daily_price "
                    "WHERE trade_date = :trade_date ORDER BY ts_code"
                ),
                {"trade_date": TARGETS["stock_moneyflow"][0]},
            ).scalars()
        ]

    downloaded: dict[tuple[str, str], pd.DataFrame] = {}
    print("开始下载并校验全部目标分区；此阶段不修改数据库。")
    for trade_date in TARGETS["daily_basic"]:
        frame = fetch_daily_basic(pro, trade_date, expected_rows[trade_date])
        downloaded[("daily_basic", trade_date)] = frame
        print(f"  daily_basic/{trade_date}: {len(frame)} 行")

    moneyflow_date = TARGETS["stock_moneyflow"][0]
    downloaded[("stock_moneyflow", moneyflow_date)] = fetch_moneyflow(
        pro, moneyflow_date, stock_codes, expected_rows[moneyflow_date]
    )
    print(
        f"  stock_moneyflow/{moneyflow_date}: "
        f"{len(downloaded[('stock_moneyflow', moneyflow_date)])} 行"
    )

    index_date = TARGETS["index_daily"][0]
    downloaded[("index_daily", index_date)] = fetch_indices(pro, index_date)
    print(
        f"  index_daily/{index_date}: "
        f"{len(downloaded[('index_daily', index_date)])} 行"
    )

    if not args.apply:
        print("dry-run 完成：所有下载数据通过校验，数据库未修改。")
        engine.dispose()
        return

    with engine.begin() as conn:
        for table_name, dates in TARGETS.items():
            for trade_date, count in partition_counts(conn, table_name, dates).items():
                if count:
                    raise RuntimeError(
                        f"写入前检查失败：{table_name}/{trade_date} 已有 {count} 行"
                    )
        for (table_name, trade_date), frame in downloaded.items():
            frame.to_sql(
                table_name,
                conn,
                index=False,
                if_exists="append",
                method="multi",
                chunksize=1000,
            )

        for table_name, dates in TARGETS.items():
            actual_counts = partition_counts(conn, table_name, dates)
            for trade_date in dates:
                expected_count = len(downloaded[(table_name, trade_date)])
                actual_count = actual_counts[trade_date]
                if actual_count != expected_count:
                    raise RuntimeError(
                        f"写入后检查失败：{table_name}/{trade_date} "
                        f"期望 {expected_count} 行，实际 {actual_count} 行"
                    )

    print("目标源数据分区已在一个事务中写入并通过行数校验。")
    engine.dispose()


if __name__ == "__main__":
    main()
