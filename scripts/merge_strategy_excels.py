"""合并 M6 / S2-6 A线 / S2-7 BC1 的「明日策略」Excel 为单文件三线版（纯文件）。

输入（均由每日编排生成，不覆盖原文件）：
  reports/复盘_<T>_专业版_明日策略.xlsx       （M6 v2 冻结线：🎯明日策略 / ⏰9：25预案）
  reports/复盘_<T>_专业版_明日策略_A线.xlsx    （S2-6 A线：🎯明日策略·A线速翻倍 / ⏰9：25预案·A线速翻倍）
  reports/复盘_<T>_专业版_明日策略_BC1.xlsx    （S2-7 BC1：🎯明日策略·BC1 / ⏰9：25预案·BC1）
输出：
  reports/复盘_<T>_专业版_明日策略_三线.xlsx
  （总览 + M6 两 sheet + A线 两 sheet + BC1 两 sheet + 原复盘其余 sheet）

在合并副本中给各线 sheet 补策略线标注；原复盘与三条单线文件保持不变。
幂等：重复运行整体重建目标文件。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from openpyxl import load_workbook  # noqa: E402
from openpyxl.styles import Font  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent

M6_STRATEGY_SHEET = "🎯明日策略"
M6_PLAN_SHEET = "⏰9：25预案"
A1_STRATEGY_SHEET = "🎯明日策略·A线速翻倍"
A1_PLAN_SHEET = "⏰9：25预案·A线速翻倍"
BC1_STRATEGY_SHEET = "🎯明日策略·题材扩散·大单洗盘线"
BC1_PLAN_SHEET = "⏰9：25预案·题材扩散·大单洗盘线"

M6_SHEETS = [M6_STRATEGY_SHEET, M6_PLAN_SHEET]
A1_SHEETS = [A1_STRATEGY_SHEET, A1_PLAN_SHEET]
BC1_SHEETS = [BC1_STRATEGY_SHEET, BC1_PLAN_SHEET]
ALL_LINE_SHEETS = M6_SHEETS + A1_SHEETS + BC1_SHEETS

# 合并副本中的策略线标注（只写进双线文件，不碰单线原文件）
ANNOTATIONS = {
    M6_STRATEGY_SHEET: (
        "策略线：M6 v2（冻结慢线，慢而稳守住本金）——与 A 线速翻倍研究线并行；"
        "两条线的差异见 A 线 sheet 顶部【策略差异对照】。"
    ),
    M6_PLAN_SHEET: (
        "策略线：M6 v2（冻结慢线）——本预案仅对 M6 信号负责；"
        "A 线挂单见「⏰9：25预案·A线速翻倍」sheet。"
    ),
    A1_STRATEGY_SHEET: (
        "策略线：S2-6 A线（速翻倍研究线，a1 判定线，全环境交易）——"
        "与 M6 v2 冻结线并行，逐条差异见下方【策略差异对照】。"
    ),
    A1_PLAN_SHEET: (
        "策略线：S2-6 A线（速翻倍研究线）——无 M6 v2 空仓规则，"
        "有 a1 信号即有挂单预案（仍以 9:25 实际竞价为准）。"
    ),
    BC1_STRATEGY_SHEET: (
        "策略线：S2-7 BC1（题材扩散·大单洗盘线，并行探索新线）——"
        "A1 × 领涨题材份额日变化≥0.0161 "
        "× lg_imb≤0，全环境交易；与 M6 v2、S2-6 A线 三线并行。"
    ),
    BC1_PLAN_SHEET: (
        "策略线：S2-7 BC1（题材扩散·大单洗盘线）——无 M6 v2 空仓规则，"
        "有 bc1 信号即有挂单预案"
        "（仍以 9:25 实际竞价为准）；卖出=T+1 开盘卖（封口）。"
    ),
}


def _copy_sheet(src_ws: Any, dst_ws: Any) -> None:
    """把源 sheet 的单元格值/加粗字体/列宽复制到目标 sheet（合并副本用）。"""
    for row in src_ws.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            target = dst_ws.cell(row=cell.row, column=cell.column,
                                 value=cell.value)
            if cell.font and cell.font.bold:
                target.font = Font(bold=True)
    for letter, dimension in src_ws.column_dimensions.items():
        dst_ws.column_dimensions[letter].width = dimension.width


def merge_tri_excel(
    m6_path: Path, a1_path: Path, bc1_path: Path, target_path: Path
) -> Path:
    """把 A线/BC1 各两 sheet 追加到 M6 文件副本之后，另存为三线文件。

    幂等：目标文件每次整体重建（先删旧目标再保存），不会叠加。
    """
    for path, label in (
        (m6_path, "M6"), (a1_path, "A线"), (bc1_path, "BC1")
    ):
        if not path.exists():
            raise RuntimeError(
                f"未找到 {label} 策略 Excel: {path}（请先运行每日编排生成）"
            )
    workbook = load_workbook(m6_path)
    a1_workbook = load_workbook(a1_path)
    bc1_workbook = load_workbook(bc1_path)
    for sheet in A1_SHEETS:
        if sheet not in a1_workbook.sheetnames:
            raise RuntimeError(f"A线 Excel 缺少 sheet: {sheet}")
    for sheet in BC1_SHEETS:
        if sheet not in bc1_workbook.sheetnames:
            raise RuntimeError(f"BC1 Excel 缺少 sheet: {sheet}")
    overview_index = (
        workbook.sheetnames.index("总览") if "总览" in workbook.sheetnames
        else 0
    )
    # M6 两 sheet 直接来自 M6 文件（副本内加策略线标注）
    for sheet in M6_SHEETS:
        if sheet not in workbook.sheetnames:
            raise RuntimeError(f"M6 Excel 缺少 sheet: {sheet}")
        workbook[sheet].cell(
            row=3, column=1, value=ANNOTATIONS[sheet]
        ).font = Font(bold=True)
    # A线 两 sheet 从 A线 文件复制，插到 M6 两 sheet 之后
    for offset, sheet in enumerate(A1_SHEETS, 1):
        ws = workbook.create_sheet(sheet, overview_index + 2 + offset)
        ws.sheet_view.showGridLines = False
        _copy_sheet(a1_workbook[sheet], ws)
        ws.cell(row=3, column=1, value=ANNOTATIONS[sheet]).font = Font(bold=True)
    # BC1 两 sheet 从 BC1 文件复制，插到 A线 两 sheet 之后
    for offset, sheet in enumerate(BC1_SHEETS, 1):
        ws = workbook.create_sheet(sheet, overview_index + 4 + offset)
        ws.sheet_view.showGridLines = False
        _copy_sheet(bc1_workbook[sheet], ws)
        ws.cell(row=3, column=1, value=ANNOTATIONS[sheet]).font = Font(bold=True)
    a1_workbook.close()
    bc1_workbook.close()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        target_path.unlink()
    workbook.save(target_path)
    workbook.close()
    return target_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="合并 M6/A线/BC1 明日策略 Excel 为单文件三线版（纯文件操作）"
    )
    parser.add_argument("--date", required=True,
                        help="信号日 T（YYYYMMDD）")
    parser.add_argument("--reports-dir", type=Path,
                        default=PROJECT_ROOT / "reports")
    parser.add_argument("--m6-xlsx", type=Path,
                        help="M6 明日策略 Excel（默认 reports/复盘_<T>_专业版_明日策略.xlsx）")
    parser.add_argument("--a1-xlsx", type=Path,
                        help="A线 明日策略 Excel（默认 reports/复盘_<T>_专业版_明日策略_A线.xlsx）")
    parser.add_argument("--bc1-xlsx", type=Path,
                        help="BC1 明日策略 Excel（默认 reports/复盘_<T>_专业版_明日策略_BC1.xlsx）")
    parser.add_argument("--target-xlsx", type=Path,
                        help="输出三线 Excel（默认 reports/复盘_<T>_专业版_明日策略_三线.xlsx）")
    args = parser.parse_args()
    trade_date = args.date
    m6_path = args.m6_xlsx or (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略.xlsx"
    )
    a1_path = args.a1_xlsx or (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略_A线.xlsx"
    )
    bc1_path = args.bc1_xlsx or (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略_BC1.xlsx"
    )
    target_path = args.target_xlsx or (
        args.reports_dir / f"复盘_{trade_date}_专业版_明日策略_三线.xlsx"
    )
    merge_tri_excel(m6_path, a1_path, bc1_path, target_path)
    print(f"三线明日策略 Excel 合并完成：{target_path}")
    print(f"  sheet 顺序：总览 → {M6_STRATEGY_SHEET}/{M6_PLAN_SHEET}"
          f"（M6 v2 冻结线）→ {A1_STRATEGY_SHEET}/{A1_PLAN_SHEET}"
          f"（A线速翻倍研究线）→ {BC1_STRATEGY_SHEET}/{BC1_PLAN_SHEET}"
          "（BC1 探索线）→ 其余复盘 sheet")
    print(f"  三线 sheet 均已加策略线标注；单线文件与原复盘未改动")


if __name__ == "__main__":
    main()
