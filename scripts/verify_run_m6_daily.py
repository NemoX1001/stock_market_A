"""M6 每日编排（run_m6_daily）独立验收器（只读库，不写生产）。

对 T 日编排产物做独立复核：
1. 数据库重算：以同一批只读表重算 T 日信号（与 run_m6_daily 同源：
   daily_signal_frame + M6 判定线 v2 = main_l1_f4（L1 题材领涨 + 首封早）），
   得到期望信号集合/市场状态/空仓原因。
2. Excel 融合：复盘_<T>_专业版_明日策略.xlsx 存在且含 🎯明日策略 / ⏰9:25预案
   两 sheet，sheet 内信号行与期望一致；原复盘_<T>_专业版.xlsx 未被覆盖
   （原文件不含新 sheet）。
3. 速览卡：m6/plans/next_day_<T+1>.md 存在，内容含数据截至 T、信号数与
   每笔信号（或空仓说明）。
4. m6/trades.csv：T 日每笔信号均有预登记行（signal_date/ts_code/up_limit/
   layer 与信号一致）；m6/daily_log.csv T 行 signals/market_state 与重算一致。

数据库写入：0 行；只读事务。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from openpyxl import load_workbook  # noqa: E402

from fill_m6_trades import (  # noqa: E402
    TRADES_COLUMNS,
    daily_signal_frame,
    event_day_status,
    main_l1_f4_signal_mask,
)
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from m6_daily_signal import (  # noqa: E402
    SIGNAL_COLUMNS,
    fmt,
    recent_trading_days,
)
from run_m6_daily import (  # noqa: E402
    PLAN_SHEET,
    STRATEGY_SHEET,
    day_market_state,
    resolve_next_trading_day,
)

def expected_state(conn: Any, trade_date: str) -> dict[str, Any]:
    """独立重算 T 日期望：信号集合 / 市场状态 / 空仓原因。

    kpl_list 缺席时按方案 A 用替代口径（preview=1），其余源缺仍报错。
    """
    from kpl_substitute_preview import preview_required
    preview = bool(preview_required(conn, trade_date))
    status = "ok"
    if not preview:
        status, status_note = event_day_status(conn, trade_date)
        if status in ("error", "data_gap"):
            raise RuntimeError(f"事件层预检失败/数据不完整：{status_note}")
        if status == "no_candidates":
            return {
                "signals": pd.DataFrame(columns=SIGNAL_COLUMNS),
                "market_state": day_market_state(conn, trade_date),
                "max_board_height": 0,
                "empty_reason": "当日无 U 事件（候选池为空）",
                "status": status,
                "preview": preview,
            }
    frame = daily_signal_frame(
        conn, trade_date, selection="main_l1_f4",
        use_substitute=preview,
    )
    signals = frame[main_l1_f4_signal_mask(frame)].copy()
    return {
        "signals": signals,
        "market_state": str(frame["market_state"].iloc[0]),
        "max_board_height": int(frame["max_board_height"].iloc[0]),
        "empty_reason": "",
        "status": status,
        "preview": preview,
    }


def sheet_cells(path: Path, sheet_name: str) -> list[str]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    ws = workbook[sheet_name]
    cells: list[str] = []
    for row in ws.iter_rows(values_only=True):
        for value in row:
            if value is not None:
                cells.append(str(value))
    workbook.close()
    return cells


def verify_day(args: argparse.Namespace) -> None:
    database_name = validate_database_name(args.database)
    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与验收器目标不一致")
        trade_date = args.date
        days_desc = recent_trading_days(conn, trade_date, 21)
        if not days_desc or days_desc[0] != trade_date:
            raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
        expected = expected_state(conn, trade_date)
        t1_date, t1_source = resolve_next_trading_day(conn, trade_date)
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()
    if read_only != "on":
        raise RuntimeError("验收器必须运行在只读事务中")

    signals = expected["signals"]
    expected_codes = sorted(str(c) for c in signals["ts_code"])
    signal_count = len(signals)
    market_state = expected["market_state"]
    empty_reason = expected["empty_reason"]
    if not empty_reason:
        if market_state == "up":
            empty_reason = "市场状态 up（近 20 日上证累计 ≥2%），冻结空仓"
        elif expected["max_board_height"] >= 7:
            empty_reason = f"过热日（最高板 {expected['max_board_height']} ≥7），冻结空仓"
        elif signal_count == 0:
            empty_reason = "无题材领涨信号（候选/领涨为空）"

    source_xlsx = args.reports_dir / f"复盘_{trade_date}_专业版.xlsx"
    target_xlsx = (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略.xlsx"
    )
    if not target_xlsx.exists():
        raise RuntimeError(f"目标 Excel 不存在: {target_xlsx}")
    if not source_xlsx.exists():
        raise RuntimeError(f"原复盘 Excel 不存在: {source_xlsx}")
    source_workbook = load_workbook(source_xlsx, read_only=True)
    source_sheets = list(source_workbook.sheetnames)
    source_workbook.close()
    for name in (STRATEGY_SHEET, PLAN_SHEET):
        if name in source_sheets:
            raise RuntimeError(f"原复盘 Excel 已被覆盖（含 {name} sheet）")

    strategy_cells = sheet_cells(target_xlsx, STRATEGY_SHEET)
    plan_cells = sheet_cells(target_xlsx, PLAN_SHEET)
    if not any(str(trade_date) in c for c in strategy_cells[:3]):
        raise RuntimeError("🎯明日策略 sheet 缺少数据截至 T 标注")
    if not any(str(t1_date) in c for c in strategy_cells[:3]):
        raise RuntimeError("🎯明日策略 sheet 缺少 T+1 日期")
    if not any(f"信号数：{signal_count}" in c for c in strategy_cells):
        raise RuntimeError(
            f"🎯明日策略 sheet 信号数不合规（期望 {signal_count}）"
        )
    if signal_count:
        for code in expected_codes:
            if not any(code in c for c in strategy_cells):
                raise RuntimeError(f"🎯明日策略 sheet 缺少信号 {code}")
    else:
        if not any("空仓" in c for c in strategy_cells):
            raise RuntimeError("🎯明日策略 sheet 空仓说明缺失")
    if not any("不追价" in c for c in plan_cells):
        raise RuntimeError("⏰9:25预案 sheet 缺少不追价分支")
    if not any(str(t1_date) in c for c in plan_cells[:2]):
        raise RuntimeError("⏰9:25预案 sheet 缺少 T+1 日期")

    expected_card = args.plans_dir / f"next_day_{t1_date}.md"
    if not expected_card.exists():
        candidates = sorted(args.plans_dir.glob("next_day_*.md"))
        matches = [
            path for path in candidates
            if f"数据截至：{trade_date}" in path.read_text(encoding="utf-8")
        ]
        if len(matches) != 1:
            raise RuntimeError(
                f"速览卡缺失或日期不一致: 期望 {expected_card.name}"
            )
        expected_card = matches[0]
    card_text = expected_card.read_text(encoding="utf-8")
    if f"数据截至：{trade_date}" not in card_text:
        raise RuntimeError(f"速览卡缺少数据截至 T 标注: {expected_card}")
    if f"信号数：{signal_count}" not in card_text:
        raise RuntimeError(f"速览卡信号数不合规（期望 {signal_count}）")
    if signal_count:
        for code in expected_codes:
            if f"| {code} |" not in card_text:
                raise RuntimeError(f"速览卡缺少信号 {code}")
    else:
        if "空仓" not in card_text:
            raise RuntimeError("速览卡空仓说明缺失")

    trades = pd.read_csv(args.trades_path, dtype=str, keep_default_na=False)
    trades_t = trades[trades["signal_date"] == trade_date]
    if expected.get("preview"):
        # 预览≠下单依据：预览日不预登记 trades 行（9:25 完整口径重跑后正式预填）
        if len(trades_t) != 0:
            raise RuntimeError(
                f"预览模式 trades.csv 不应有 T 日预登记行: {len(trades_t)}"
            )
    else:
        if len(trades_t) != signal_count:
            raise RuntimeError(
                f"trades.csv T 日行数不合规: {len(trades_t)} != {signal_count}"
            )
        by_code = {
            str(row.ts_code): row
            for row in trades_t.itertuples(index=False)
        }
        for _, sig in signals.iterrows():
            code = str(sig["ts_code"])
            if code not in by_code:
                raise RuntimeError(f"trades.csv 缺少信号 {code}")
            row = by_code[code]
            if str(row.layer) != str(sig.get("layer") or ""):
                raise RuntimeError(f"{code} trades layer 与信号不一致")
            if fmt(sig["up_limit"]) and str(row.up_limit) != fmt(sig["up_limit"]):
                raise RuntimeError(f"{code} trades up_limit 与信号不一致")

    log = pd.read_csv(args.log_path, dtype=str, keep_default_na=False)
    if not log[log["trade_date"] == trade_date].empty:
        log_row = log[log["trade_date"] == trade_date].iloc[0]
        if str(log_row["signals"]) != str(signal_count):
            raise RuntimeError("daily_log signals 与重算不一致")
        if str(log_row["market_state"]) != market_state:
            raise RuntimeError("daily_log market_state 与重算不一致")

    print("run_m6_daily 每日编排独立验收通过")
    if expected.get("preview"):
        print("  ⚠️ 预览模式：kpl_list 缺席，替代口径预案；预览≠下单依据")
    print(f"  T={trade_date} / T+1={t1_date}（来源 {t1_source}）/ "
          f"信号={signal_count} / 市场状态={market_state}")
    if empty_reason:
        print(f"  空仓: {empty_reason}")
    print(f"  Excel: {target_xlsx}（{STRATEGY_SHEET}/{PLAN_SHEET} 存在，"
          "原复盘未覆盖）")
    print(f"  速览卡: {expected_card} / trades 与 daily_log 与重算一致")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="run_m6_daily 每日编排独立验收（只读，不写库）"
    )
    parser.add_argument("--date", required=True, help="信号日 T（YYYYMMDD）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--reports-dir", type=Path,
                        default=PROJECT_ROOT / "reports")
    parser.add_argument("--plans-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "plans")
    parser.add_argument("--signals-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "signals")
    parser.add_argument("--trades-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "trades.csv")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "daily_log.csv")
    args = parser.parse_args()
    verify_day(args)


if __name__ == "__main__":
    main()
