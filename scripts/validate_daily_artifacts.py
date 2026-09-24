"""Validate the structural integrity of daily Excel artifacts."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable

from openpyxl import load_workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BASE_REQUIRED_SHEETS = {"总览", "🔥题材作战室", "连板梯队"}
TRI_REQUIRED_SHEETS = {
    "总览",
    "🎯明日策略",
    "⏰9：25预案",
    "🎯明日策略·A线速翻倍",
    "⏰9：25预案·A线速翻倍",
    "🎯明日策略·题材扩散·大单洗盘线",
    "⏰9：25预案·题材扩散·大单洗盘线",
}
FORMULA_ERRORS = {"#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A"}


def _workbook_errors(path: Path, required_sheets: set[str]) -> list[str]:
    if not path.exists():
        return [f"文件不存在: {path.name}"]
    errors: list[str] = []
    try:
        workbook = load_workbook(path, read_only=True, data_only=False)
    except Exception as exc:
        return [f"无法打开 {path.name}: {type(exc).__name__}: {exc}"]
    try:
        missing = sorted(required_sheets - set(workbook.sheetnames))
        if missing:
            errors.append(f"{path.name} 缺少 sheet: {', '.join(missing)}")
        for worksheet in workbook.worksheets:
            for row in worksheet.iter_rows():
                for cell in row:
                    value = cell.value
                    if isinstance(value, str) and value.strip() in FORMULA_ERRORS:
                        errors.append(
                            f"{path.name}/{worksheet.title}!{cell.coordinate}={value}"
                        )
    finally:
        workbook.close()
    return errors


def validate_daily_artifacts(
    trade_date: str,
    reports_dir: Path,
    *,
    require_three_line: bool = True,
) -> list[str]:
    base = reports_dir / f"复盘_{trade_date}_专业版.xlsx"
    errors = _workbook_errors(base, BASE_REQUIRED_SHEETS)
    if require_three_line:
        triple = reports_dir / f"复盘_{trade_date}_专业版_明日策略_三线.xlsx"
        errors.extend(_workbook_errors(triple, TRI_REQUIRED_SHEETS))
    return errors


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, dest="trade_date")
    parser.add_argument(
        "--reports-dir", type=Path, default=PROJECT_ROOT / "reports",
    )
    parser.add_argument(
        "--base-only", action="store_true",
        help="只校验基础复盘，不要求三线工作簿",
    )
    args = parser.parse_args(argv)
    errors = validate_daily_artifacts(
        args.trade_date,
        args.reports_dir,
        require_three_line=not args.base_only,
    )
    if errors:
        print("❌ 日报产物质量门失败：")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"✅ {args.trade_date} 复盘与策略工作簿结构校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
