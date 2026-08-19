"""三线每日一键流程（run_daily 之后：M6 + A线 + BC1 明日策略 → 合并为单 Excel）。

把每日收盘后的三条策略线收敛为一条命令，并产出单文件三线版明日策略：
1. （可选）`run_daily.py [T]`——生产数据入库 + 生成复盘 Excel
   （仅当显式传 `--with-run-daily` 时执行；默认假定用户已手动跑过）。
2. `scripts/run_m6_daily.py`——M6 v2 冻结线：信号 + trades 预登记 + M6 Excel + 速览卡。
3. `scripts/verify_run_m6_daily.py`——M6 独立验收（只读库）。
4. `scripts/s2_6_daily_signal.py`——S2-6 A线：A 线信号 CSV。
5. `scripts/verify_s2_6_daily_signal.py`——A线 独立验收（只读库）。
6. `scripts/run_s2_6_daily.py`——A线：Excel + 速览卡 + trades 预登记。
7. `scripts/s2_7_daily_signal.py`——S2-7 BC1：BC1 信号 CSV。
8. `scripts/verify_s2_7_daily_signal.py`——BC1 独立验收（只读库）。
9. `scripts/run_s2_7_daily.py`——BC1：Excel + 速览卡 + trades 预登记。
10. `scripts/merge_strategy_excels.py`——合并 → 复盘_<T>_专业版_明日策略_三线.xlsx。

本脚本只做编排（子进程 + 前置检查），不修改任何策略工具实现；三线环节
数据库写入 0（run_daily 环节为生产正式入口，仅 --with-run-daily 时执行）。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    validate_database_name,
)
from m6_daily_signal import latest_trading_day  # noqa: E402


def build_flow_plan(
    *,
    database: str,
    trade_date: str,
    with_run_daily: bool,
    skip_verify: bool,
) -> list[tuple[str, str, list[str]]]:
    """构建执行计划（纯函数，可离线测试）：(描述, 脚本路径, 参数)。"""
    steps: list[tuple[str, str, list[str]]] = []
    if with_run_daily:
        steps.append((
            "run_daily（生产入库 + 复盘 Excel，正式入口）",
            "run_daily.py",
            [trade_date],
        ))
    steps.append((
        "M6 明日策略 + 9:25 预案（只读库）",
        "scripts/run_m6_daily.py",
        ["--database", database, "--date", trade_date],
    ))
    if not skip_verify:
        steps.append((
            "M6 独立验收（只读库）",
            "scripts/verify_run_m6_daily.py",
            ["--date", trade_date, "--database", database],
        ))
    steps.append((
        "A线 每日信号（只读库）",
        "scripts/s2_6_daily_signal.py",
        ["--database", database, "--date", trade_date],
    ))
    if not skip_verify:
        steps.append((
            "A线 独立验收（只读库）",
            "scripts/verify_s2_6_daily_signal.py",
            [str(PROJECT_ROOT / "s26" / "signals" / f"T_{trade_date}.csv"),
             "--database", database, "--selection", "a1"],
        ))
    steps.append((
        "A线 明日策略 + 9:25 预案（只读库）",
        "scripts/run_s2_6_daily.py",
        ["--database", database, "--date", trade_date],
    ))
    steps.append((
        "BC1 每日信号（只读库）",
        "scripts/s2_7_daily_signal.py",
        ["--database", database, "--date", trade_date],
    ))
    if not skip_verify:
        steps.append((
            "BC1 独立验收（只读库）",
            "scripts/verify_s2_7_daily_signal.py",
            [str(PROJECT_ROOT / "s27" / "signals" / f"T_{trade_date}.csv"),
             "--database", database],
        ))
    steps.append((
        "BC1 明日策略 + 9:25 预案（只读库）",
        "scripts/run_s2_7_daily.py",
        ["--database", database, "--date", trade_date],
    ))
    steps.append((
        "合并三线明日策略 Excel（纯文件）",
        "scripts/merge_strategy_excels.py",
        ["--date", trade_date],
    ))
    return steps


def run_step(step: tuple[str, str, list[str]]) -> None:
    description, script, args = step
    script_path = PROJECT_ROOT / script
    print(f"\n{'=' * 60}")
    print(f"🚀 正在执行: {description}")
    print(f"{'=' * 60}")
    command = [sys.executable, str(script_path), *args]
    subprocess.run(command, check=True, cwd=PROJECT_ROOT)
    print(f"✅ 步骤完成: {description}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="三线每日一键流程：M6 + A线 + BC1 明日策略 → 单文件三线 Excel"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date",
                        help="信号日 T（YYYYMMDD）；默认 daily_price 最新交易日")
    parser.add_argument("--with-run-daily", action="store_true",
                        help="先执行 run_daily.py（生产入库 + 复盘 Excel）")
    parser.add_argument("--skip-verify", action="store_true",
                        help="跳过三条策略线的独立验收步骤")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    if args.with_run_daily and not args.date:
        print("--with-run-daily 需要显式 --date（run_daily 按指定交易日入库）")
        sys.exit(1)

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        trade_date = args.date or latest_trading_day(conn)

    source_xlsx = PROJECT_ROOT / "reports" / f"复盘_{trade_date}_专业版.xlsx"
    if not args.with_run_daily and not source_xlsx.exists():
        print(f"❌ 未找到当日复盘 Excel: {source_xlsx}")
        print("   请先手动运行 run_daily.py（或 export_report.py）生成当日复盘，")
        print("   或加 --with-run-daily --date <T> 让流程自动执行 run_daily。")
        sys.exit(1)

    plan = build_flow_plan(
        database=database_name,
        trade_date=trade_date,
        with_run_daily=args.with_run_daily,
        skip_verify=args.skip_verify,
    )
    print(f"\n📅 三线每日一键流程（T={trade_date}）共 {len(plan)} 步")
    try:
        for step in plan:
            run_step(step)
    except subprocess.CalledProcessError as exc:
        print(f"\n❌ 流程中断：{exc.cmd[1]} 失败（返回码 {exc.returncode}）")
        print("   修复后重跑本流程（幂等）。kpl_list 缺席已按方案 A 降级为")
        print("   预览预案（不中断，标注待 9:25 复核）；其余源（limit_list_d /")
        print("   kpl_concept_cons / stk_auction 等）仍缺则停，补齐后重跑。")
        sys.exit(1)

    target_xlsx = (
        PROJECT_ROOT / "reports"
        / f"复盘_{trade_date}_专业版_明日策略_三线.xlsx"
    )
    print(f"\n{'=' * 60}")
    print("🎉 三线每日一键流程完成")
    print(f"  明日策略（三线）Excel: {target_xlsx}")
    print(f"  M6 速览卡: {PROJECT_ROOT / 'm6' / 'plans'}")
    print(f"  A线 速览卡: {PROJECT_ROOT / 's26' / 'plans'}")
    print(f"  BC1 速览卡: {PROJECT_ROOT / 's27' / 'plans'}")
    print(f"  M6/A线/BC1 单线文件仍保留；原复盘未覆盖；数据库写入 0（run_daily 环节除外）")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
