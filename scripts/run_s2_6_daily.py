"""S2-6 每日编排（run_daily 之后一键产出 A 线明日策略 + 9:25 预案；只读库）。

与 run_m6_daily 同模式，但服务于并行的 S2-6 A 线（速翻倍研究线）：
1. 数据新鲜度自检（复用 M6 口径）：daily_price / index_daily /
   raw_limit_list_d / raw_kpl_list / raw_kpl_concept_cons / raw_stk_auction
   均有 T 日数据，缺任一 → 停并报错（提示先跑 run_daily）。
2. 信号来源：s26/signals/T_<T>.csv（由 s2_6_daily_signal.py 生成，a1 判定线）。
3. Excel 融合：reports/复盘_<T>_专业版.xlsx 追加 🎯明日策略·A线速翻倍 /
   ⏰9：25预案·A线速翻倍 两 sheet，另存为
   reports/复盘_<T>_专业版_明日策略_A线.xlsx（不覆盖原复盘，也不覆盖 M6 的
   _明日策略.xlsx）。
4. 策略差异对照：sheet 顶部【策略差异对照】明确 M6 v2（冻结慢线）与 S2-6 A线
   （速翻倍研究线）在定位 / 空仓规则 / 判定线 / 买卖点 / 状态上的不同。
5. 速览卡：s26/plans/next_day_<T+1>.md（T+1 来源：库下一交易日 / Tushare
   交易日历 / 周历估算回退）。
6. trades 预登记：s26/trades.csv 重建（全部 A 线信号日；T 的信号行
   exit_date=T+1，auction_price/open_price 待 T+1 收盘后由 fill_s2_6_trades
   自动回填），并回填 s26/daily_log.csv 的 fillable/filled/exited。

数据库写入：0 行；只读事务。不接入 run_daily.py 正式产物链；不改动 M6 冻结
工具与产物。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from sqlalchemy import text  # noqa: E402
from s26_common import (  # noqa: E402（与 fill_s2_6_trades 共用）
    BOOL_COLUMNS,
    REQUIRED_COLUMNS,
    a1_signal_mask,
    load_a_line_signal_csv,
    parallel_counts,
)
from strategy_terms import A1_GLOSSARY  # noqa: E402（三线共用术语口径）


from openpyxl import load_workbook  # noqa: E402
from openpyxl.styles import Font  # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from fill_s2_6_trades import (  # noqa: E402
    merge_existing,
    prefilled_rows_from_signals,
    update_daily_log_prefill,
)
from m6_daily_signal import (  # noqa: E402
    fmt,
    latest_trading_day,
    recent_trading_days,
)
from run_m6_daily import (  # noqa: E402（复用冻结编排的只读基础设施）
    T1_SOURCE_LABELS,
    freshness_check,
    resolve_next_trading_day,
    write_md_card,
)

STRATEGY_SHEET = "🎯明日策略·A线速翻倍"
PLAN_SHEET = "⏰9：25预案·A线速翻倍"

STRATEGY_HEADERS = [
    "序号", "ts_code", "名称", "层", "连板", "应挂单价(up_limit)",
    "T日一字板", "9:25 预案",
]
PLAN_HEADERS = [
    "ts_code", "名称", "层", "应挂单价(up_limit)", "T日一字板",
    "9:25 动作", "记录",
]


# 策略差异对照（M6 v2 冻结线 vs S2-6 A线研究线）：sheet 与速览卡共用，作为
# “标注清楚策略有什么不同”的单一事实来源。
DIFF_LINES = [
    "定位：M6 v2 = 慢而稳守住本金（已冻结固化，不再改动）；"
    "S2-6 A线 = 速翻倍研究线（前向模拟中，与 M6 并行、互不影响）",
    "空仓规则：M6 v2 = 大盘 up 空仓 + 过热（最高板≥7）空仓；"
    "A线 a1 = 全环境交易，无空仓规则（up/热环境反而最强，仅并行记账观测）",
    "判定线：M6 v2 = L1 题材领涨 × 首封早(sel_f4)；"
    "A线 a1 = 封单强(当日 eligible 中位) × 题材扩散≥3 × 首封早",
    "买点：相同 —— T 日涨停排队买（应挂单价 = up_limit）",
    "卖点：相同 —— T+1 开盘卖（20bp 口径，已封口）；A线另并行记账 "
    "V1(2%) 条件退出（研究线：T+1 开盘 ≥ 挂单价×1.02 → 持有至 T+2 开盘卖，"
    "否则仍 T+1 开盘卖；9:25 可判，见 s26/trades.csv cond_* 列）",
    "一字板：相同 —— 不可买、不挂单",
    "状态：M6 = 冻结固化；A线 = 前向判据 ≥40 交易日 / ≥30 笔可成交，"
    "a2/a3/a4/b1 仅并行记账不判定",
    "—— 术语口径 ——",
    *A1_GLOSSARY,
]


# ---------------------------------------------------------------------------
# 信号 CSV 装载（纯函数，可离线测试）
# ---------------------------------------------------------------------------

def build_strategy_rows(signals: pd.DataFrame) -> list[list[str]]:
    """🎯明日策略·A线速翻倍 sheet 的信号行（a1 判定线，应挂单价=up_limit）。"""
    rows: list[list[str]] = []
    ordered = signals.sort_values(["ts_code"]) if len(signals) else signals
    for index, (_, sig) in enumerate(ordered.iterrows(), 1):
        one_word = bool(sig["one_word_t_open"])
        hint = (
            "一字板不追价（口径不可买）"
            if one_word else "竞价≤挂单价买入，否则不追价"
        )
        rows.append([
            str(index),
            str(sig["ts_code"]),
            str(sig.get("name") or ""),
            str(sig.get("layer") or ""),
            str(sig.get("board_streak") or ""),
            fmt(sig["up_limit"]),
            "是" if one_word else "否",
            hint,
        ])
    return rows


def build_plan_rows(signals: pd.DataFrame) -> list[list[str]]:
    """⏰9：25预案·A线速翻倍 sheet 的信号速查行。"""
    rows: list[list[str]] = []
    ordered = signals.sort_values(["ts_code"]) if len(signals) else signals
    for _, sig in ordered.iterrows():
        one_word = bool(sig["one_word_t_open"])
        action = (
            "不挂单（口径不可买）"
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
            "竞价价 → s26/trades.csv auction_price；"
            "开盘≥挂单价×1.02 → cond_hold=1（持有至 T+2 开盘卖）",
        ])
    return rows


def _write_block(
    ws: Any, start_row: int, title: str, lines: list[str],
) -> int:
    ws.cell(row=start_row, column=1, value=title).font = Font(bold=True)
    for offset, line in enumerate(lines, 1):
        ws.cell(row=start_row + offset, column=1, value=line)
    return start_row + len(lines) + 2


def append_a_line_sheets(
    source_path: Path,
    target_path: Path,
    meta: dict[str, Any],
    strategy_rows: list[list[str]],
    plan_rows: list[list[str]],
    diff_lines: list[str] | None = None,
) -> None:
    """加载原复盘 Excel，把两 sheet 插到「总览」之后另存（不覆盖原文件）。"""
    diff_lines = DIFF_LINES if diff_lines is None else diff_lines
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
    counts = meta["parallel"]
    if signal_count == 0:
        conclusion = (
            "明日无 A 线挂单：今日 a1 判定线无信号（a1 全量计数 "
            f"{counts['a1']}，其中一字板不可成交）。A线无空仓规则，"
            "无信号即等待下一交易日。"
        )
    else:
        conclusion = (
            f"明日有 {signal_count} 笔 A 线可操作信号：竞价 ≤ 应挂单价"
            "（up_limit）且非一字板 → 按挂单价买入；竞价 > 应挂单价 → "
            "不追价。请按「⏰9：25预案·A线速翻倍」sheet 逐笔执行并记录。"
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
        f"明日策略·A线速翻倍（{meta['trade_date']} 收盘 → "
        f"T+1={meta['t1_date']}）"
    )
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = (
        f"数据截至 {meta['trade_date']}（run_daily 后）｜生成 "
        f"{meta['generated_at']}｜T+1 来源：{meta['t1_source_label']}｜"
        f"信号来源：s26/signals/T_{meta['trade_date']}.csv"
    )
    if meta.get("preview_note"):
        ws["A3"] = f"⚠️ {meta['preview_note']}"
        ws["A3"].font = Font(bold=True, color="FF0000")
    ws["A4"] = "【核心结论】"
    ws["A4"].font = Font(bold=True)
    ws["A5"] = conclusion
    ws["A5"].font = Font(bold=True)
    ws["A7"] = "【策略差异对照（M6 v2 冻结线 vs S2-6 A线研究线）】"
    ws["A7"].font = Font(bold=True)
    for offset, line in enumerate(diff_lines, 1):
        ws.cell(row=7 + offset, column=1, value=line)
    block_end = 8 + len(diff_lines)
    ws.cell(row=block_end, column=1,
            value="【今日概况】").font = Font(bold=True)
    ws.cell(row=block_end + 1, column=1, value=(
        f"判定线 a1 信号（可成交）：{signal_count} 笔　"
        f"并行记账：a2={counts['a2']} a3={counts['a3']} "
        f"a4={counts['a4']} b1={counts['b1']}"
    ))
    ws.cell(row=block_end + 2, column=1, value=(
        f"情绪档：{meta['sentiment']}　大盘：{meta['market_state']}　"
        f"最高板：{meta['max_board_height']} 板　"
        f"封单中位：{meta['seal_med']}"
    ))
    header_row = block_end + 4
    ws.cell(row=header_row, column=1,
            value="【信号清单（a1 判定线）】").font = Font(bold=True)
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
            "今日 a1 判定线无信号 → 明日无 A 线挂单（并行记账计数照常记录）"
        ))
    for column, width in enumerate(
        [6, 12, 12, 6, 6, 16, 10, 40], 1
    ):
        ws.column_dimensions[get_column_letter(column)].width = width

    ws = workbook.create_sheet(PLAN_SHEET, plan_index)
    ws.sheet_view.showGridLines = False
    ws["A1"] = f"9:25 竞价预案·A线速翻倍（T+1={meta['t1_date']}）"
    ws["A1"].font = Font(bold=True, size=13)
    if meta.get("preview_note"):
        ws["A2"] = f"⚠️ {meta['preview_note']}"
        ws["A2"].font = Font(bold=True, color="FF0000")
    ws["A2"] = (
        "总纲：与 M6 同一撮合口径（T 日涨停排队买 → T+1 开盘卖）；"
        "A线无空仓规则，有 a1 信号即有挂单预案，但仍以 9:25 实际竞价为准；"
        "卖点并行记账 V1(2%) 条件退出（T+1 开盘≥挂单价×1.02 → 持有至 "
        "T+2 开盘卖）；纸上模拟，不构成交易指令。"
    )
    ws["A4"] = "【核心结论】"
    ws["A4"].font = Font(bold=True)
    if signal_count == 0:
        plan_conclusion = "今日 a1 无信号 → 明日无 A 线挂单、无需盯竞价。"
    else:
        plan_conclusion = (
            f"明日有 {signal_count} 笔 A 线信号：9:25 竞价后逐笔对照下方分支"
            "执行，并把竞价价记入 s26/trades.csv 的 auction_price。"
        )
    ws["A5"] = plan_conclusion
    ws["A5"].font = Font(bold=True)
    ws["A7"] = "【执行分支】（仅当明日有信号时适用）"
    ws["A7"].font = Font(bold=True)
    row = 8
    for line in [
        "竞价价 ≤ 挂单价 且非一字板 → 按挂单价买入（trades.filled=1）",
        "竞价价 > 挂单价 → 不追价（trades.filled=0，记录原因）",
        "T 日一字板 → 口径不可买，不挂单",
        "竞价价缺失 → 9:25 人工记录后复核",
        "卖出：T+1 开盘价 ≥ 挂单价×1.02 → cond_hold=1（V1(2%) 条件退出"
        "并行记账：持有至 T+2 开盘卖）；否则 cond_hold=0，T+1 开盘卖",
    ]:
        ws.cell(row=row, column=1, value=line)
        row += 1
    row += 1
    ws.cell(row=row, column=1,
            value="【信号速查（a1 判定线）】").font = Font(bold=True)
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
            "今日无信号 → 明日无 A 线挂单，无需操作"
        ))
    for column, width in enumerate(
        [12, 12, 6, 16, 10, 44, 30], 1
    ):
        ws.column_dimensions[get_column_letter(column)].width = width

    target_path.parent.mkdir(parents=True, exist_ok=True)
    if meta.get('preview_note'):
        from report_quality import mark_preview_sheets
        mark_preview_sheets(workbook, (STRATEGY_SHEET, PLAN_SHEET), signal_count)
    workbook.save(target_path)


# ---------------------------------------------------------------------------
# 速览卡（markdown）
# ---------------------------------------------------------------------------

def build_md_card(
    meta: dict[str, Any], signals: pd.DataFrame,
    diff_lines: list[str] | None = None,
) -> str:
    diff_lines = DIFF_LINES if diff_lines is None else diff_lines
    counts = meta["parallel"]
    lines = [
        f"# 明日策略速览·A线速翻倍（{meta['t1_date']}）",
        "",
        f"- 生成时间：{meta['generated_at']} ｜ 数据截至：{meta['trade_date']}"
        f"（run_daily 后）｜ T+1 来源：{meta['t1_source_label']}",
    ]
    if meta.get("preview_note"):
        lines.append(f"- ⚠️ {meta['preview_note']}")
    lines += [
        f"- 判定线 a1 信号：{meta['signal_count']} 笔 ｜ 并行记账："
        f"a2={counts['a2']} a3={counts['a3']} a4={counts['a4']} "
        f"b1={counts['b1']}",
        f"- 情绪档：{meta['sentiment']} ｜ 大盘：{meta['market_state']} ｜ "
        f"最高板：{meta['max_board_height']} ｜ 封单中位：{meta['seal_med']}",
        "",
        "## 策略差异（M6 v2 冻结线 vs S2-6 A线研究线）",
        "",
    ]
    for line in diff_lines:
        lines.append(f"- {line}")
    lines.append("")
    lines.append("## 信号清单（a1 判定线，应挂单价=up_limit(T)）")
    lines.append("")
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
            "- [ ] 竞价价填入 s26/trades.csv 的 auction_price"
            "（人工记录，次日复核）"
        )
        lines.append(
            "- [ ] 记 T+1 开盘价：开盘 ≥ 挂单价×1.02 → cond_hold=1"
            "（V1(2%) 条件退出：持有至 T+2 开盘卖，T+2 收盘后回填）"
        )
    else:
        lines.append(f"> 今日 a1 无信号 → 明日无 A 线挂单，无需操作。")
        lines.append("")
        lines.append("## 9:25 检查清单（T+1）")
        lines.append("")
        lines.append("- [ ] 今日无 A 线信号，无挂单操作")
    lines.append("")
    lines.append(
        "> 纸上模拟：不构成交易指令；真实成交以次日 9:25 竞价为准"
        "（docs/S2_6_FORWARD_DESIGN.md §4）。"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="S2-6 每日编排：run_daily 后一键产出 A 线明日策略 + "
                    "9:25 预案（只读库，不写生产）"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date",
                        help="信号日 T（YYYYMMDD）；默认 daily_price 最新交易日")
    parser.add_argument("--signals-dir", type=Path,
                        default=PROJECT_ROOT / "s26" / "signals")
    parser.add_argument("--trades-path", type=Path,
                        default=PROJECT_ROOT / "s26" / "trades.csv")
    parser.add_argument("--log-path", type=Path,
                        default=PROJECT_ROOT / "s26" / "daily_log.csv")
    parser.add_argument("--plans-dir", type=Path,
                        default=PROJECT_ROOT / "s26" / "plans")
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
        # 方案 A：kpl_list 缺席 → 预览模式（替代口径出预案，9:25 复核）
        preview_mode = bool(stale) and set(stale) == {"raw_kpl_list"}
        hard_stale = {k: v for k, v in stale.items() if k != "raw_kpl_list"}
        if hard_stale:
            raise RuntimeError(
                "数据未就绪（缺则停，请先运行 run_daily 补齐）："
                + "；".join(f"{source} {note}"
                           for source, note in hard_stale.items())
            )
        t1_date, t1_source = resolve_next_trading_day(conn, trade_date)
        signal_path = args.signals_dir / f"T_{trade_date}.csv"
        if not signal_path.exists():
            raise RuntimeError(
                f"未找到 A 线信号 CSV: {signal_path}（请先运行 "
                "scripts/s2_6_daily_signal.py 生成当日信号）"
            )
        frame = load_a_line_signal_csv(signal_path)
        signals = frame[a1_signal_mask(frame)].copy()
        counts = parallel_counts(frame)
        if len(frame):
            csv_preview = (
                str(frame["preview"].iloc[0]).strip() == "1"
                if "preview" in frame.columns else False
            )
            if csv_preview != preview_mode:
                raise RuntimeError(
                    f"信号 CSV 预览标记与库态不一致：CSV preview={int(csv_preview)} "
                    f"vs 库内 kpl 缺席={int(preview_mode)}；请重新运行 "
                    "s2_6_daily_signal.py 后再编排"
                )
        if preview_mode:
            # 预览≠下单依据：不预登记 trades 行；9:25 完整口径重跑后正式预填
            prefill_rows = pd.DataFrame()
        else:
            all_files = sorted(args.signals_dir.glob("T_*.csv"))
            all_frames = [
                load_a_line_signal_csv(path) for path in all_files
            ]
            all_signals = pd.concat(all_frames, ignore_index=True)
            if "preview" in all_signals.columns:
                all_signals = all_signals[
                    ~all_signals["preview"].astype(str).eq("1")
                ].copy()
            all_signals = all_signals[a1_signal_mask(all_signals)].copy()
            prefill_rows = prefilled_rows_from_signals(
                conn, all_signals, t1_overrides={trade_date: t1_date}
            )
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()
    if read_only != "on":
        raise RuntimeError("编排工具必须运行在只读事务中")

    existing = pd.DataFrame()
    if args.trades_path.exists():
        existing = pd.read_csv(args.trades_path, dtype=str,
                               keep_default_na=False)
    trades = merge_existing(existing, prefill_rows)
    args.trades_path.parent.mkdir(parents=True, exist_ok=True)
    trades.to_csv(args.trades_path, index=False, na_rep="")
    update_daily_log_prefill(args.log_path, trades)

    source_xlsx = args.reports_dir / f"复盘_{trade_date}_专业版.xlsx"
    target_xlsx = (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略_A线.xlsx"
    )
    if not source_xlsx.exists():
        raise RuntimeError(
            f"未找到当日复盘 Excel: {source_xlsx}（请先运行 run_daily / "
            "export_report 生成当日复盘）"
        )
    seal_med = str(frame["seal_med"].iloc[0]) if len(frame) else ""
    from kpl_substitute_preview import preview_note
    meta = {
        "trade_date": trade_date,
        "t1_date": t1_date,
        "t1_source_label": T1_SOURCE_LABELS.get(t1_source, t1_source),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "signal_count": int(len(signals)),
        "parallel": counts,
        "sentiment": str(frame["sentiment"].iloc[0]) if len(frame) else "",
        "market_state": str(frame["market_state"].iloc[0]) if len(frame) else "",
        "max_board_height": int(frame["max_board_height"].iloc[0])
        if len(frame) else 0,
        "seal_med": seal_med,
        "preview_mode": preview_mode,
        "preview_note": preview_note() if preview_mode else "",
    }
    append_a_line_sheets(
        source_xlsx, target_xlsx, meta,
        build_strategy_rows(signals), build_plan_rows(signals),
    )
    card = build_md_card(meta, signals)
    card_path = write_md_card(card, args.plans_dir, t1_date)

    print(f"S2-6 每日编排（{trade_date} 收盘 → T+1={t1_date}）"
          f"{'（预览，待 9:25 复核）' if preview_mode else ''}完成")
    if preview_mode:
        print(f"  ⚠️ kpl_list 缺席：替代口径预览预案，待 9:25 完整口径复核；"
              f"预览≠下单依据")
    print(f"  信号来源: {signal_path}")
    print(f"  a1 可成交={len(signals)} / 并行记账: a2={counts['a2']} "
          f"a3={counts['a3']} a4={counts['a4']} b1={counts['b1']}")
    print(f"  情绪档={meta['sentiment']} / 大盘={meta['market_state']} / "
          f"最高板={meta['max_board_height']}")
    if preview_mode:
        print(f"  trades 预登记: 预览模式跳过（9:25 完整口径复核后正式预填）")
    else:
        print(f"  trades 预登记: {args.trades_path}（{len(trades)} 行，"
              f"今日新增 {len(prefill_rows)} 行）")
    print(f"  Excel: {target_xlsx}（追加 {STRATEGY_SHEET}/{PLAN_SHEET}，"
          "未覆盖原复盘与 M6 产物）")
    print(f"  速览卡: {card_path}")
    print(f"  数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
