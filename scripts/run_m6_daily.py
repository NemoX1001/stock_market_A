"""M6 每日编排（run_daily 之后一键产出“明日策略 + 9:25 预案”；只读库）。

目标（用户拍板，2026-08-15）：每日收盘后、run_daily 手工补完当日数据后，
根据当日（T）数据产出明天（T+1）的策略和预案：
1. 数据新鲜度自检：daily_price / index_daily / raw_limit_list_d /
   raw_kpl_list / raw_kpl_concept_cons / raw_stk_auction 均有 T 日数据，
   缺任一 → 停并报错（提示先跑 run_daily）。
2. 信号清单：m6/signals/T_<T>.csv（与 m6_daily_signal 同源，main 判定线）
   + m6/daily_log.csv 信号侧行；无候选/空仓日只记日志。
3. trades 预登记：m6/trades.csv 重建（全部信号日；T 的信号行 exit_date=T+1，
   auction/open 待 T+1 收盘后由 fill_m6_trades 自动回填）。
4. Excel 融合：reports/复盘_<T>_专业版.xlsx 追加 🎯明日策略 / ⏰9:25预案
   两 sheet，另存为 reports/复盘_<T>_专业版_明日策略.xlsx（不覆盖原复盘）。
5. 速览卡：m6/plans/next_day_<T+1>.md（T+1 来源：库下一交易日 / Tushare
   交易日历 / 周历估算回退）。

数据库写入：0 行；只读事务。不接入 run_daily.py 正式产物链。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from openpyxl import load_workbook  # noqa: E402
from openpyxl.styles import Font  # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

from fill_m6_trades import (  # noqa: E402
    daily_signal_frame,
    event_day_status,
    main_l1_f4_signal_mask,
    main_signal_mask,
    merge_existing,
    next_trading_day,
    prefilled_rows_from_signals,
    update_daily_log_prefill,
)
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from m6_daily_signal import (  # noqa: E402
    OVERHEAT_THRESHOLD,
    SELECTION_CHOICES,
    SIGNAL_COLUMNS,
    daily_log_row,
    fmt,
    latest_trading_day,
    load_sh_index,
    recent_trading_days,
    sh_cum20_single,
    to_float,
    update_daily_log,
    write_signal_csv,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402
from strategy_terms import M6_GLOSSARY  # noqa: E402（三线共用术语口径）

S2_CONTRACT = load_s2_contract()

STRATEGY_SHEET = "🎯明日策略"
PLAN_SHEET = "⏰9：25预案"

FRESHNESS_SOURCES = [
    ("daily_price", "daily_price"),
    ("index_daily", "index_daily"),
    ("raw_limit_list_d", "raw_limit_list_d"),
    ("raw_kpl_list", "raw_kpl_list"),
    ("raw_kpl_concept_cons", "raw_kpl_concept_cons"),
    ("raw_stk_auction", "raw_stk_auction"),
]

T1_SOURCE_LABELS = {
    "db": "库内下一交易日",
    "tushare": "Tushare 交易日历",
    "heuristic": "周历估算（节假日请以实际交易日历为准）",
}

def selection_mask(frame: pd.DataFrame, selection: str) -> pd.Series:
    """按选择线取信号掩码（与 m6_daily_signal.assemble_day_signal 一致）。"""
    if selection == "main":
        return main_signal_mask(frame)
    if selection == "main_l1_f4":
        return main_l1_f4_signal_mask(frame)
    if selection == "sel_f4":
        return main_signal_mask(frame) & frame["is_sel_f4"].astype(bool)
    raise ValueError(f"未知选择线: {selection}")


STRATEGY_HEADERS = [
    "序号", "ts_code", "名称", "层", "连板", "题材领涨",
    "应挂单价(up_limit)", "T日一字板", "sel_f4(首封早)", "预案",
]
PLAN_HEADERS = [
    "ts_code", "名称", "层", "应挂单价(up_limit)", "T日一字板",
    "9:25 动作", "记录",
]


# ---------------------------------------------------------------------------
# 数据新鲜度 / 交易日历
# ---------------------------------------------------------------------------

def freshness_check(conn: Any, trade_date: str) -> dict[str, str]:
    """数据新鲜度自检：各表需有 trade_date=T 的行；返回缺失清单（空=就绪）。"""
    stale: dict[str, str] = {}
    for label, table in FRESHNESS_SOURCES:
        latest = conn.execute(text(
            f"SELECT max(trade_date) FROM {table}"
        )).scalar()
        has_day = conn.execute(text(
            f"SELECT count(*) FROM {table} WHERE trade_date = :d"
        ), {"d": trade_date}).scalar()
        if not has_day:
            stale[label] = (
                f"无 {trade_date} 数据（表最新 {latest or '无数据'}）"
            )
    if not conn.execute(text(
        "SELECT count(*) FROM stock_basic"
    )).scalar():
        stale["stock_basic"] = "空表（无基础信息）"
    return stale


def next_weekday(value: str) -> str:
    """value 之后第一个非周末日（YYYYMMDD）。"""
    day = datetime.strptime(value, "%Y%m%d") + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day.strftime("%Y%m%d")


def resolve_next_trading_day(conn: Any, trade_date: str) -> tuple[str, str]:
    """返回 (T+1 交易日, 来源)。来源：db → tushare → heuristic 回退。"""
    db_day = next_trading_day(conn, trade_date)
    if db_day is not None:
        return db_day, "db"
    start = next_weekday(trade_date)
    try:
        from runtime import get_tushare_pro
        pro = get_tushare_pro()
        end = (datetime.strptime(start, "%Y%m%d") + timedelta(days=21)
               ).strftime("%Y%m%d")
        cal = pro.trade_cal(
            exchange="SSE", start_date=start, end_date=end,
            is_open="1", fields="cal_date",
        )
        if cal is not None and not cal.empty and "cal_date" in cal.columns:
            day = str(cal["cal_date"].astype(str).min())
            if day > trade_date:
                return day, "tushare"
    except Exception:
        pass
    return start, "heuristic"


def day_market_state(conn: Any, trade_date: str) -> str:
    """单日市场状态（无候选日仍可计算，用于空仓原因标注）。"""
    days_desc = recent_trading_days(conn, trade_date, 21)
    if not days_desc or days_desc[0] != trade_date:
        raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")
    days = list(reversed(days_desc))
    sh_index = load_sh_index(conn, days)
    sh_map = {
        str(row.trade_date): to_float(row.pct_chg)
        for row in sh_index.itertuples(index=False)
    }
    cum20 = sh_cum20_single(sh_map, days)
    return market_state(cum20, S2_CONTRACT)


# ---------------------------------------------------------------------------
# Excel sheet 内容构建（纯函数，可离线测试）
# ---------------------------------------------------------------------------

def build_strategy_rows(signals: pd.DataFrame) -> list[list[str]]:
    """🎯明日策略 sheet 的信号行（main 判定线，应挂单价=up_limit）。"""
    rows: list[list[str]] = []
    ordered = signals.sort_values(["ts_code"]) if len(signals) else signals
    for index, (_, sig) in enumerate(ordered.iterrows(), 1):
        one_word = bool(sig["one_word_t_open"])
        hint = (
            "一字板不追价（冻结口径不可买）"
            if one_word else "竞价≤挂单价买入，否则不追价"
        )
        rows.append([
            str(index),
            str(sig["ts_code"]),
            str(sig.get("name") or ""),
            str(sig.get("layer") or ""),
            str(sig.get("board_streak") or ""),
            "是" if sig["theme_leader"] else "否",
            fmt(sig["up_limit"]),
            "是" if one_word else "否",
            "是" if sig["is_sel_f4"] else "否",
            hint,
        ])
    return rows


def build_plan_rows(signals: pd.DataFrame) -> list[list[str]]:
    """⏰9:25预案 sheet 的信号速查行。"""
    rows: list[list[str]] = []
    ordered = signals.sort_values(["ts_code"]) if len(signals) else signals
    for _, sig in ordered.iterrows():
        one_word = bool(sig["one_word_t_open"])
        action = (
            "不挂单（冻结口径不可买）"
            if one_word else
            "竞价≤挂单价 → 按挂单价买入；竞价>挂单价 → 不追价"
        )
        rows.append([
            str(sig["ts_code"]),
            str(sig.get("name") or ""),
            str(sig.get("layer") or ""),
            fmt(sig["up_limit"]),
            "是" if one_word else "否",
            action,
            "竞价价 → m6/trades.csv auction_price",
        ])
    return rows


def _write_block(
    ws: Any, start_row: int, title: str, lines: list[str],
) -> int:
    ws.cell(row=start_row, column=1, value=title).font = Font(bold=True)
    for offset, line in enumerate(lines, 1):
        ws.cell(row=start_row + offset, column=1, value=line)
    return start_row + len(lines) + 2


def append_plan_sheets(
    source_path: Path,
    target_path: Path,
    meta: dict[str, Any],
    strategy_rows: list[list[str]],
    plan_rows: list[list[str]],
) -> None:
    """加载原复盘 Excel，把两 sheet 插到「总览」之后另存（不覆盖原文件）。"""
    workbook = load_workbook(source_path)
    for name in (STRATEGY_SHEET, PLAN_SHEET):
        if name in workbook.sheetnames:
            del workbook[name]
    overview_index = (
        workbook.sheetnames.index("总览") if "总览" in workbook.sheetnames
        else 0
    )
    strategy_index = overview_index + 1
    plan_index = strategy_index + 1

    signal_count = meta["signal_count"]
    market_state = meta["market_state"]
    if market_state == "up":
        conclusion = (
            "明日空仓，无需挂单操作：市场状态为 up"
            "（近 20 日上证累计 ≥2%），冻结口径整日空仓。"
        )
    elif meta["overheat_skip"]:
        conclusion = (
            f"明日空仓，无需挂单操作：过热日"
            f"（最高板 {meta['max_board_height']} ≥{OVERHEAT_THRESHOLD}），"
            "冻结口径整日空仓。"
        )
    elif signal_count == 0:
        conclusion = "明日空仓，无需挂单操作：今日无题材领涨信号，无买入标的。"
    else:
        conclusion = (
            f"明日有 {signal_count} 笔可操作信号：竞价 ≤ 应挂单价"
            "（up_limit）且非一字板 → 按挂单价买入；竞价 > 应挂单价 → "
            "不追价。请按「⏰9：25预案」sheet 逐笔执行并记录。"
        )
    if meta.get("preview_note"):
        conclusion = (
            f"⚠️ 以上为预览信号（kpl_list 缺席，替代口径）："
            f"待 9:25 完整口径复核后以正式信号为准，预览≠下单依据。"
            f"{conclusion}"
        )

    ws = workbook.create_sheet(STRATEGY_SHEET, strategy_index)
    ws.sheet_view.showGridLines = False
    ws["A1"] = (
        f"明日策略（{meta['trade_date']} 收盘 → T+1={meta['t1_date']}）"
    )
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = (
        f"数据截至 {meta['trade_date']}（run_daily 后）｜生成 "
        f"{meta['generated_at']}｜T+1 来源：{meta['t1_source_label']}"
    )
    if meta.get("preview_note"):
        ws["A3"] = f"⚠️ {meta['preview_note']}"
        ws["A3"].font = Font(bold=True, color="FF0000")
    ws["A4"] = "【核心结论】"
    ws["A4"].font = Font(bold=True)
    ws["A5"] = conclusion
    ws["A5"].font = Font(bold=True)
    ws["A7"] = "【关键数据】"
    ws["A7"].font = Font(bold=True)
    ws["A8"] = (
        f"市场状态：{market_state}"
        f"{'（空仓）' if market_state == 'up' else ''}"
        f"　过热日：{'是' if meta['overheat_skip'] else '否'}"
    )
    ws["A9"] = (
        f"最高板：{meta['max_board_height']} 板　"
        f"题材领涨：{meta['theme_leaders']} 只"
    )
    ws["A10"] = f"信号数：{signal_count}（判定线 {meta['selection']}）"
    term_row = 12
    ws.cell(row=term_row, column=1, value="【判定线口径】").font = Font(bold=True)
    for offset, line in enumerate(M6_GLOSSARY, 1):
        ws.cell(row=term_row + offset, column=1, value=line)
    header_row = term_row + len(M6_GLOSSARY) + 2
    ws.cell(row=header_row, column=1, value="【信号清单】").font = Font(bold=True)
    header_row += 1
    for column, header in enumerate(STRATEGY_HEADERS, 1):
        ws.cell(row=header_row, column=column, value=header).font = (
            Font(bold=True)
        )
    if strategy_rows:
        for offset, row in enumerate(strategy_rows, 1):
            for column, value in enumerate(row, 1):
                ws.cell(row=header_row + offset, column=column, value=value)
    else:
        ws.cell(row=header_row + 1, column=1, value=(
            f"无信号 → 空仓：{meta['empty_reason']}"
        ))
    for column, width in enumerate(
        [6, 12, 12, 6, 6, 10, 16, 10, 14, 34], 1
    ):
        ws.column_dimensions[get_column_letter(column)].width = width

    ws = workbook.create_sheet(PLAN_SHEET, plan_index)
    ws.sheet_view.showGridLines = False
    ws["A1"] = f"9:25 竞价预案（T+1={meta['t1_date']}）"
    ws["A1"].font = Font(bold=True, size=13)
    if meta.get("preview_note"):
        ws["A2"] = f"⚠️ {meta['preview_note']}"
        ws["A2"].font = Font(bold=True, color="FF0000")
    ws["A2"] = (
        "总纲：T+1 09:25 竞价后，按「竞价价 vs 应挂单价(up_limit)」逐笔"
        "对照执行；纸上模拟，不构成交易指令（M6 设计 §3）。"
    )
    ws["A4"] = "【核心结论】"
    ws["A4"].font = Font(bold=True)
    if market_state == "up" or meta["overheat_skip"] or signal_count == 0:
        plan_conclusion = "今日空仓 → 9:25 无需挂单、无需盯竞价。"
    else:
        plan_conclusion = (
            f"明日有 {signal_count} 笔信号：9:25 竞价后逐笔对照下方分支"
            "执行，并把竞价价记入 m6/trades.csv 的 auction_price。"
        )
    ws["A5"] = plan_conclusion
    ws["A5"].font = Font(bold=True)
    ws["A7"] = "【执行分支】（仅当明日有信号时适用）"
    ws["A7"].font = Font(bold=True)
    row = 8
    for line in [
        "竞价价 ≤ 挂单价 且非一字板 → 按挂单价买入（trades.filled=1）",
        "竞价价 > 挂单价 → 不追价（trades.filled=0，记录原因）",
        "T 日一字板 → 冻结口径不可买，不挂单",
        "竞价价缺失 → 9:25 人工记录后复核",
    ]:
        ws.cell(row=row, column=1, value=line)
        row += 1
    row += 1
    ws.cell(row=row, column=1, value="【信号速查】").font = Font(bold=True)
    header_row = row + 1
    for column, header in enumerate(PLAN_HEADERS, 1):
        ws.cell(row=header_row, column=column, value=header).font = (
            Font(bold=True)
        )
    if plan_rows:
        for offset, line in enumerate(plan_rows, 1):
            for column, value in enumerate(line, 1):
                ws.cell(row=header_row + offset, column=column, value=value)
    else:
        ws.cell(row=header_row + 1, column=1, value=(
            "今日无信号 → 空仓，无需操作"
        ))
    for column, width in enumerate(
        [12, 12, 6, 16, 10, 44, 30], 1
    ):
        ws.column_dimensions[get_column_letter(column)].width = width

    target_path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(target_path)


# ---------------------------------------------------------------------------
# 速览卡（markdown）
# ---------------------------------------------------------------------------

def build_md_card(
    meta: dict[str, Any], signals: pd.DataFrame
) -> str:
    lines = [
        f"# 明日策略速览（{meta['t1_date']}）",
        "",
        f"- 生成时间：{meta['generated_at']} ｜ 数据截至：{meta['trade_date']}"
        f"（run_daily 后）｜ T+1 来源：{meta['t1_source_label']}",
    ]
    if meta.get("preview_note"):
        lines.append(f"- ⚠️ {meta['preview_note']}")
    lines += [
        f"- 市场状态：{meta['market_state']}"
        f"- 市场状态：{meta['market_state']}"
        f"{'（空仓）' if meta['market_state'] == 'up' else ''}"
        f" ｜ 过热日：{'是' if meta['overheat_skip'] else '否'}"
        f" ｜ 最高板：{meta['max_board_height']}"
        f" ｜ 题材领涨：{meta['theme_leaders']}"
        f" ｜ 信号数：{meta['signal_count']}"
        f"（判定线 {meta['selection']}）",
        "",
        "## 信号清单（应挂单价=up_limit(T)）",
        "",
    ]
    ordered = signals.sort_values(["ts_code"]) if len(signals) else signals
    if len(ordered):
        lines.append("| ts_code | 名称 | 层 | 连板 | 应挂单价 | T日一字板 | 预案 |")
        lines.append("|---|---|---|---|---|---|---|")
        for _, sig in ordered.iterrows():
            one_word = bool(sig["one_word_t_open"])
            hint = (
                "一字板不追价" if one_word else
                "竞价≤挂单价买入，否则不追价"
            )
            lines.append(
                f"| {sig['ts_code']} | {sig.get('name') or ''} | "
                f"{sig.get('layer') or ''} | {sig.get('board_streak') or ''} | "
                f"{fmt(sig['up_limit'])} | {'是' if one_word else '否'} | "
                f"{hint} |"
            )
        lines.append("")
        lines.append("## 9:25 检查清单（T+1）")
        lines.append("")
        lines.append("- [ ] 竞价价 ≤ 应挂单价 且非一字板 → 按挂单价买入")
        lines.append("- [ ] 竞价价 > 应挂单价 → 不追价")
        lines.append(
            "- [ ] 竞价价填入 m6/trades.csv 的 auction_price"
            "（次日 fill_m6_trades 自动回填/人工复核）"
        )
    else:
        lines.append(f"> 空仓：{meta['empty_reason']}")
        lines.append("")
        lines.append("## 9:25 检查清单（T+1）")
        lines.append("")
        lines.append("- [ ] 今日空仓，无挂单操作")
    lines.append("")
    lines.append("## 判定线口径")
    lines.append("")
    lines += [f"- {line}" for line in M6_GLOSSARY]
    lines.append("")
    lines.append(
        "> 纸上模拟：不构成交易指令；真实成交以次日 9:25 竞价为准"
        "（docs/M6_FORWARD_SIM_DESIGN.md §3）。"
    )
    return "\n".join(lines)


def write_md_card(card: str, plans_dir: Path, t1_date: str) -> Path:
    plans_dir.mkdir(parents=True, exist_ok=True)
    path = plans_dir / f"next_day_{t1_date}.md"
    path.write_text(card, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 信号清单聚合（trades 预填输入）
# ---------------------------------------------------------------------------

def load_all_signals(signals_dir: Path) -> pd.DataFrame:
    files = sorted(signals_dir.glob("T_*.csv"))
    if not files:
        return pd.DataFrame(columns=SIGNAL_COLUMNS)
    frame = pd.concat(
        [pd.read_csv(path, dtype=str, keep_default_na=False) for path in files],
        ignore_index=True,
    )
    for column in ("excluded", "theme_leader", "overheat", "market_state_up",
                   "is_sel_f4", "one_word_t_open"):
        if column not in frame.columns:
            raise RuntimeError(f"信号 CSV 缺少列: {column}")
        frame[column] = frame[column].astype(str).eq("True").astype(bool)
    return frame


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="M6 每日编排：run_daily 后一键产出明日策略 + 9:25 预案"
                    "（只读库，不写生产）"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date",
                        help="信号日 T（YYYYMMDD）；默认 daily_price 最新交易日")
    parser.add_argument("--selection", choices=SELECTION_CHOICES, default="main_l1_f4",
                    help="判定线：main_l1_f4=M6 v2 冻结（L1 题材领涨+首封早）；main=旧 v1（题材领涨全层）；sel_f4=并行记账（全层+首封早）")
    parser.add_argument("--signals-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "signals")
    parser.add_argument("--trades-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "trades.csv")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "m6" / "daily_log.csv")
    parser.add_argument("--plans-dir", type=Path,
                        default=PROJECT_ROOT / "m6" / "plans")
    parser.add_argument("--reports-dir", type=Path,
                        default=PROJECT_ROOT / "reports")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)
    engine = engine_for_database(database_name)

    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与编排工具目标不一致")
        trade_date = args.date or latest_trading_day(conn)
        days_desc = recent_trading_days(conn, trade_date, 21)
        if not days_desc or days_desc[0] != trade_date:
            raise RuntimeError(f"{trade_date} 不是 daily_price 中的交易日")

        stale = freshness_check(conn, trade_date)
        # 方案 A：kpl_list 缺席 → 预览模式（替代口径出预案，9:25 复核）；
        # 其余源仍缺 → 缺则停。
        preview_mode = bool(stale) and set(stale) == {"raw_kpl_list"}
        hard_stale = {k: v for k, v in stale.items() if k != "raw_kpl_list"}
        if hard_stale:
            raise RuntimeError(
                "数据未就绪（缺则停，请先运行 run_daily 补齐）："
                + "；".join(f"{source} {note}"
                           for source, note in hard_stale.items())
            )
        if preview_mode:
            status, status_note = "ok", ""
        else:
            status, status_note = event_day_status(conn, trade_date)
            if status == "error":
                raise RuntimeError(f"事件层预检失败：{status_note}")
            if status == "data_gap":
                raise RuntimeError(
                    f"数据不完整（{status_note}）。请先补齐当日源数据后重跑。"
                )
        t1_date, t1_source = resolve_next_trading_day(conn, trade_date)

        frame = pd.DataFrame(columns=SIGNAL_COLUMNS)
        signals = pd.DataFrame(columns=SIGNAL_COLUMNS)
        theme_leaders = 0
        empty_reason = ""
        if not preview_mode and status == "no_candidates":
            market_state_value = day_market_state(conn, trade_date)
            empty_reason = "当日无 U 事件（候选池为空）"
        else:
            try:
                frame = daily_signal_frame(
                    conn, trade_date, selection=args.selection,
                    use_substitute=preview_mode,
                )
            except RuntimeError as exc:
                if "没有 N∈[1,4]" not in str(exc):
                    raise
                market_state_value = day_market_state(conn, trade_date)
                empty_reason = f"候选池为空（{exc}）"
        if not frame.empty:
            max_board_height = int(frame["max_board_height"].iloc[0])
            overheat_skip = bool(max_board_height >= OVERHEAT_THRESHOLD)
            market_state_value = str(frame["market_state"].iloc[0])
            theme_leaders = int(frame["theme_leader"].sum())
            signals = frame[selection_mask(frame, args.selection)].copy()
        else:
            max_board_height = 0
            overheat_skip = False

        out_path: Path | None = None
        if not frame.empty:
            out_path = write_signal_csv(frame, args.signals_dir, trade_date)
        from kpl_substitute_preview import preview_note
        log_row = daily_log_row(
            trade_date, frame, market_state_value,
            max_board_height, overheat_skip,
        )
        if empty_reason:
            log_row["notes"] = empty_reason
        elif preview_mode:
            log_row["notes"] = preview_note()
        update_daily_log(args.log_path, log_row)

        if preview_mode:
            # 预览≠下单依据：不预登记 trades 行；9:25 完整口径重跑后正式预填
            trades = pd.DataFrame()
            if args.trades_path.exists():
                trades = pd.read_csv(args.trades_path, dtype=str,
                                     keep_default_na=False)
        else:
            all_signals = load_all_signals(args.signals_dir)
            if len(all_signals) and "preview" in all_signals.columns:
                # 预览日（kpl 缺席 data_gap）的预览行不得进入正式 trades 预填
                # （M6 CSV 落盘 True/False，A线/BC1 落盘 1/0，统一判真值）
                all_signals = all_signals[
                    ~all_signals["preview"].astype(str).str.lower()
                    .isin(["1", "true"])
                ].copy()
            signal_rows = (
                all_signals[selection_mask(all_signals, args.selection)].copy()
                if len(all_signals) else all_signals
            )
            t1_overrides = {trade_date: t1_date} if t1_date else {}
            rows = prefilled_rows_from_signals(
                conn, signal_rows, t1_overrides=t1_overrides
            )
            existing = pd.DataFrame()
            if args.trades_path.exists():
                existing = pd.read_csv(args.trades_path, dtype=str,
                                       keep_default_na=False)
            trades = merge_existing(existing, rows)
            args.trades_path.parent.mkdir(parents=True, exist_ok=True)
            trades.to_csv(args.trades_path, index=False, na_rep="")
            update_daily_log_prefill(args.log_path, trades)

        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()
    if read_only != "on":
        raise RuntimeError("编排工具必须运行在只读事务中")

    if not empty_reason:
        if market_state_value == "up":
            empty_reason = "市场状态 up（近 20 日上证累计 ≥2%），冻结空仓"
        elif overheat_skip:
            empty_reason = (
                f"过热日（最高板 {max_board_height} ≥{OVERHEAT_THRESHOLD}），"
                "冻结空仓"
            )
        elif len(signals) == 0:
            empty_reason = "无题材领涨信号（候选/领涨为空）"

    source_xlsx = args.reports_dir / f"复盘_{trade_date}_专业版.xlsx"
    target_xlsx = (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略.xlsx"
    )
    if not source_xlsx.exists():
        raise RuntimeError(
            f"未找到当日复盘 Excel: {source_xlsx}（请先运行 run_daily / "
            "export_report 生成当日复盘）"
        )
    meta = {
        "trade_date": trade_date,
        "t1_date": t1_date,
        "t1_source_label": T1_SOURCE_LABELS.get(t1_source, t1_source),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market_state": market_state_value,
        "overheat_skip": overheat_skip,
        "max_board_height": max_board_height,
        "theme_leaders": theme_leaders,
        "signal_count": int(len(signals)),
        "selection": args.selection,
        "empty_reason": empty_reason,
        "preview_mode": preview_mode,
        "preview_note": preview_note() if preview_mode else "",
    }
    append_plan_sheets(
        source_xlsx, target_xlsx, meta,
        build_strategy_rows(signals), build_plan_rows(signals),
    )
    card = build_md_card(meta, signals)
    card_path = write_md_card(card, args.plans_dir, t1_date)

    print(f"M6 每日编排（{trade_date} 收盘 → T+1={t1_date}）"
          f"{'（预览，待 9:25 复核）' if preview_mode else ''}完成")
    print(f"  信号清单: {out_path or '（无候选，未生成 CSV）'}")
    print(f"  信号={len(signals)} / 市场状态={market_state_value} / "
          f"过热={int(overheat_skip)} / 最高板={max_board_height}")
    if empty_reason:
        print(f"  空仓: {empty_reason}")
    print(f"  Excel: {target_xlsx}（追加 {STRATEGY_SHEET}/{PLAN_SHEET}，"
          "未覆盖原复盘）")
    print(f"  速览卡: {card_path}（T+1 来源：{T1_SOURCE_LABELS.get(t1_source, t1_source)}）")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
