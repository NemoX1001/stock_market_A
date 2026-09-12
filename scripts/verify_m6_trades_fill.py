"""M6 trades 预填 / 窗口外重放 独立验收器（只读库）。

独立从信号 CSV + 生产库重算，与 fill_m6_trades 的产物逐项核对：
- m6/trades.csv：契约列 / 唯一键 / 信号字段与信号清单一致 / T+1 竞价价与
  raw_stk_auction 一致（库缺失时接受人工 9:25 首记） / T+1 开盘价与
  daily_price 一致 / 退出口径（exit_date=下一交易日） / gross/net 公式
  （gross=open/up_limit−1，net=gross−20bp） / filled 默认语义。
- reports/m6_window_evidence_*/：manifest 只读声明 / 契约列 / 唯一键 /
  逐行 DB 重算一致 / audit 计数一致 / 文件哈希与 manifest 一致。

人工字段（filled/fill_reason/notes）允许与预填默认不同（9:25 人工复核结果），
仅做语义一致性提示，不做硬失败。
"""

from __future__ import annotations

import argparse
import gzip
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)

TRADES_COLUMNS = [
    "signal_date", "ts_code", "name", "layer", "theme_leader", "overheat",
    "market_state_up", "up_limit", "is_sel_f4", "auction_price", "filled",
    "fill_reason", "exit_date", "open_price", "gross_return", "net_return",
    "notes",
]
# Accept the frozen legacy schema and the provenance-aware schema, but no
# arbitrary extras or missing columns. Keep this independent of the writer.
EXTENDED_COLUMNS = TRADES_COLUMNS + [
    'auto_filled', 'filled_source', 'auto_fill_reason', 'auto_notes',
    'actual_entry_price', 'actual_exit_price', 'actual_fees',
    'actual_gross_return', 'actual_net_return',
]


def valid_trade_columns(columns):
    return list(columns) in (TRADES_COLUMNS, EXTENDED_COLUMNS)


SIGNAL_DERIVED = [
    "signal_date", "ts_code", "name", "layer", "theme_leader", "overheat",
    "market_state_up", "up_limit", "is_sel_f4",
]
BUSINESS_KEY = ["signal_date", "ts_code"]
COST_BPS = 0.002


def parse_bool(value: str) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes")


def load_signal_map(signals_dir: Path) -> dict[tuple[str, str], dict]:
    result: dict[tuple[str, str], dict] = {}
    for path in sorted(signals_dir.glob("T_*.csv")):
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        for _, row in frame.iterrows():
            key = (str(row["trade_date"]), str(row["ts_code"]))
            result[key] = {
                "name": str(row.get("name") or ""),
                "layer": str(row.get("layer") or ""),
                "theme_leader": parse_bool(str(row.get("theme_leader") or "0")),
                "overheat": parse_bool(str(row.get("overheat") or "0")),
                "market_state_up": parse_bool(
                    str(row.get("market_state_up") or "0")
                ),
                "up_limit": str(row.get("up_limit") or ""),
                "is_sel_f4": parse_bool(str(row.get("is_sel_f4") or "0")),
                "one_word_t_open": parse_bool(
                    str(row.get("one_word_t_open") or "0")
                ),
                "excluded": parse_bool(str(row.get("excluded") or "1")),
            }
    return result


def next_trading_day(conn, trade_date: str) -> str | None:
    day = conn.execute(text(
        "SELECT min(trade_date) FROM daily_price WHERE trade_date > :d"
    ), {"d": trade_date}).scalar()
    return str(day) if day is not None else None


def db_quote(conn, trade_date: str, codes: list[str]) -> dict[str, float]:
    if not codes:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, price FROM raw_stk_auction "
        "WHERE trade_date = :d AND ts_code = ANY(:codes)"
    ), {"d": trade_date, "codes": codes}).fetchall()
    return {str(r.ts_code): float(r.price) for r in rows}


def db_open(conn, trade_date: str, codes: list[str]) -> dict[str, float]:
    if not codes:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, open FROM daily_price "
        "WHERE trade_date = :d AND ts_code = ANY(:codes)"
    ), {"d": trade_date, "codes": codes}).fetchall()
    return {str(r.ts_code): float(r.open) for r in rows}


def check_trades_csv(
    conn, path: Path, signals_dir: Path
) -> dict[str, int]:
    if not path.exists():
        raise RuntimeError(f"trades CSV 不存在: {path}")
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    if not valid_trade_columns(frame.columns):
        raise RuntimeError("trades CSV 契约列不一致")
    if frame.empty:
        raise RuntimeError("trades CSV 为空（信号日应为空仓日）")
    dup = frame[["signal_date", "ts_code"]].duplicated().sum()
    if dup:
        raise RuntimeError(f"trades CSV 存在重复业务键: {dup}")

    signal_map = load_signal_map(signals_dir)
    counts = {"rows": int(len(frame)), "manual_override": 0,
              "pending": 0, "db_missing_auction": 0}
    for _, row in frame.iterrows():
        signal_date = str(row["signal_date"])
        ts_code = str(row["ts_code"])
        sig = signal_map.get((signal_date, ts_code))
        if sig is None:
            raise RuntimeError(
                f"trades 行缺少对应信号清单: {signal_date} {ts_code}"
            )
        for column in SIGNAL_DERIVED:
            if column in ("signal_date", "ts_code"):
                continue
            expected = str(sig[column])
            if column in ("theme_leader", "overheat", "market_state_up",
                          "is_sel_f4"):
                expected = "1" if sig[column] else "0"
            if str(row[column]) != expected:
                raise RuntimeError(
                    f"trades 行信号字段 {column} 与清单不一致: "
                    f"{row[column]} != {expected} ({signal_date} {ts_code})"
                )
        t1 = next_trading_day(conn, signal_date)
        if t1 is not None:
            if str(row["exit_date"]) != t1:
                raise RuntimeError(
                    f"exit_date 非下一交易日: {row['exit_date']} != {t1} "
                    f"({signal_date} {ts_code})"
                )
            auctions = db_quote(conn, t1, [ts_code])
            opens = db_open(conn, t1, [ts_code])
            if str(row["auction_price"]):
                if ts_code in auctions:
                    expected = f"{auctions[ts_code]:.6g}"
                    if abs(float(row["auction_price"]) - auctions[ts_code]) > 1e-9:
                        raise RuntimeError(
                            f"auction_price 与库不一致: {row['auction_price']} "
                            f"!= {expected} ({signal_date} {ts_code})"
                        )
                else:
                    counts["db_missing_auction"] += 1
            elif ts_code in auctions:
                counts["pending"] += 1
            if str(row["open_price"]):
                if ts_code not in opens:
                    raise RuntimeError(
                        f"open_price 存在但库无 T+1 行情: {signal_date} {ts_code}"
                    )
                if abs(float(row["open_price"]) - opens[ts_code]) > 1e-9:
                    raise RuntimeError(
                        f"open_price 与库不一致: {row['open_price']} "
                        f"!= {opens[ts_code]} ({signal_date} {ts_code})"
                    )
        up_limit = float(row["up_limit"]) if str(row["up_limit"]) else None
        if (str(row["filled"]) == "1" and str(row["gross_return"])
                and str(row["open_price"]) and up_limit):
            gross = float(row["open_price"]) / up_limit - 1.0
            if abs(float(row["gross_return"]) - round(gross, 6)) > 1e-9:
                raise RuntimeError(
                    f"gross_return 公式不合规: {row['gross_return']} "
                    f"!= {round(gross, 6)} ({signal_date} {ts_code})"
                )
            expected_net = round(gross - COST_BPS, 6)
            if str(row["net_return"]) and (
                abs(float(row["net_return"]) - expected_net) > 1e-9
            ):
                raise RuntimeError(
                    f"net_return 公式不合规: {row['net_return']} "
                    f"!= {expected_net} ({signal_date} {ts_code})"
                )
        if str(row["filled"]) == "1":
            auction = (float(row["auction_price"])
                       if str(row["auction_price"]) else None)
            if (auction is not None and up_limit is not None
                    and auction > up_limit + 1e-9):
                counts["manual_override"] += 1
    return counts


def check_window_asset(conn, run_dir: Path) -> dict[str, int]:
    manifest_path = run_dir / "manifest.json"
    audit_path = run_dir / "audit.json"
    trades_path = run_dir / "window_trades.csv.gz"
    for path in (manifest_path, audit_path, trades_path):
        if not path.exists():
            raise RuntimeError(f"窗口证据资产缺失: {path}")
    import json
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    if manifest.get("mode") != "m6_window_evidence":
        raise RuntimeError("窗口证据 manifest mode 不合规")
    if manifest.get("status") != "complete":
        raise RuntimeError("窗口证据 manifest 状态非 complete")
    if manifest.get("database_writes") != 0:
        raise RuntimeError("窗口证据 manifest 声明了数据库写入")
    if manifest.get("transaction_read_only") != "on":
        raise RuntimeError("窗口证据 manifest 未声明只读事务")
    if manifest.get("frozen") is not False:
        raise RuntimeError("窗口证据必须显式 frozen=False（非冻结补充证据）")
    if manifest.get("outputs", {}).get("window_trades.csv.gz", {}).get(
        "sha256"
    ) != sha256(trades_path):
        raise RuntimeError("窗口证据 window_trades.csv.gz 哈希与 manifest 不一致")
    if manifest.get("audit_sha256") != sha256(audit_path):
        raise RuntimeError("窗口证据 audit.json 哈希与 manifest 不一致")

    frame = pd.read_csv(
        gzip.open(trades_path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )
    if not valid_trade_columns(frame.columns):
        raise RuntimeError("窗口证据 trades 契约列不一致")
    unique = frame[["signal_date", "ts_code"]].drop_duplicates().shape[0]
    if unique != len(frame):
        raise RuntimeError("窗口证据 trades 存在重复业务键")
    if audit.get("trades_rows") != int(len(frame)):
        raise RuntimeError("窗口证据 audit trades_rows 与 CSV 不一致")
    if audit.get("unique_keys") != unique:
        raise RuntimeError("窗口证据 audit unique_keys 与 CSV 不一致")
    per_day = audit.get("per_day", [])
    if not per_day:
        raise RuntimeError("窗口证据 audit 缺少 per_day")

    ok = 0
    for _, row in frame.iterrows():
        signal_date = str(row["signal_date"])
        ts_code = str(row["ts_code"])
        t1 = next_trading_day(conn, signal_date)
        if t1 is None:
            raise RuntimeError(
                f"窗口证据行缺 T+1: {signal_date} {ts_code}"
            )
        if str(row["exit_date"]) != t1:
            raise RuntimeError(
                f"窗口证据 exit_date 非下一交易日: {signal_date} {ts_code}"
            )
        auctions = db_quote(conn, t1, [ts_code])
        opens = db_open(conn, t1, [ts_code])
        if str(row["auction_price"]):
            if ts_code not in auctions or abs(
                float(row["auction_price"]) - auctions[ts_code]
            ) > 1e-9:
                raise RuntimeError(
                    f"窗口证据 auction_price 与库不一致: {signal_date} {ts_code}"
                )
        if str(row["open_price"]):
            if ts_code not in opens or abs(
                float(row["open_price"]) - opens[ts_code]
            ) > 1e-9:
                raise RuntimeError(
                    f"窗口证据 open_price 与库不一致: {signal_date} {ts_code}"
                )
        up_limit = float(row["up_limit"]) if str(row["up_limit"]) else None
        if str(row["filled"]) == "1" and str(row["gross_return"]) and up_limit:
            expected = round(float(row["open_price"]) / up_limit - 1.0, 6)
            if abs(float(row["gross_return"]) - expected) > 1e-9:
                raise RuntimeError(
                    f"窗口证据 gross_return 公式不合规: {signal_date} {ts_code}"
                )
        ok += 1
    return {"rows": int(len(frame)), "checked": ok,
            "days": len(per_day)}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="M6 trades 预填 / 窗口外重放独立验收（只读库）"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--trades-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "trades.csv")
    parser.add_argument("--signals-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "signals")
    parser.add_argument("--window-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)
    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与验收器目标不一致")
        trades_counts = check_trades_csv(
            conn, args.trades_path, args.signals_dir
        )
        window_counts = None
        if args.window_dir is not None:
            window_counts = check_window_asset(conn, args.window_dir)
        transaction.rollback()

    print("M6 trades 预填 / 窗口证据独立验收通过")
    print(f"  trades.csv: rows={trades_counts['rows']} "
          f"/ db_missing_auction={trades_counts['db_missing_auction']} "
          f"/ pending={trades_counts['pending']} "
          f"/ manual_override={trades_counts['manual_override']}")
    if window_counts is not None:
        print(f"  window: rows={window_counts['rows']} "
              f"/ checked={window_counts['checked']} "
              f"/ days={window_counts['days']}")
    print("  数据库写入：0")


if __name__ == "__main__":
    main()
