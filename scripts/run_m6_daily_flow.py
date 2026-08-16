"""M6 每日一键流程（run_daily 之后：复盘 Excel → 明日策略 → 独立验收）。

把每日收盘后的 M6 流程收敛为一条命令：
1. （可选）`run_daily.py [T]`——生产数据入库 + 生成复盘 Excel
   （仅当显式传 `--with-run-daily` 时执行；默认假定用户已手动跑过）。
2. `scripts/run_m6_daily.py`——明日策略 + 9:25 预案（只读库）。
3. `scripts/verify_run_m6_daily.py`——独立验收（只读库）。

本脚本本身只做编排（子进程 + 前置检查），不修改 run_daily/export_report/
run_m6_daily 的实现；M6 环节数据库写入 0（run_daily 环节为生产正式入口，
仅 --with-run-daily 时执行）。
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
        "run_m6_daily（明日策略 + 9:25 预案，只读库）",
        "scripts/run_m6_daily.py",
        ["--database", database, "--date", trade_date],
    ))
    if not skip_verify:
        steps.append((
            "verify_run_m6_daily（独立验收，只读库）",
            "scripts/verify_run_m6_daily.py",
            ["--date", trade_date, "--database", database],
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
        description="M6 每日一键流程：run_daily 之后 复盘 Excel → 明日策略 → 验收"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--date",
                        help="信号日 T（YYYYMMDD）；默认 daily_price 最新交易日")
    parser.add_argument("--with-run-daily", action="store_true",
                        help="先执行 run_daily.py（生产入库 + 复盘 Excel）")
    parser.add_argument("--skip-verify", action="store_true",
                        help="跳过独立验收步骤")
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
    print(f"\n📅 M6 每日一键流程（T={trade_date}）共 {len(plan)} 步")
    try:
        for step in plan:
            run_step(step)
    except subprocess.CalledProcessError as exc:
        print(f"\n❌ 流程中断：{exc.cmd[1]} 失败（返回码 {exc.returncode}）")
        sys.exit(1)

    target_xlsx = PROJECT_ROOT / "reports" / f"复盘_{trade_date}_专业版_明日策略.xlsx"
    print(f"\n{'=' * 60}")
    print("🎉 M6 每日一键流程完成")
    print(f"  明日策略 Excel: {target_xlsx}")
    print(f"  速览卡: {PROJECT_ROOT / 'm6' / 'plans'}")
    print(f"  若 run_m6_daily 报“数据未就绪”，请先补齐四源"
          "（limit_list_d/kpl_list/kpl_concept_cons/stk_auction）后再跑。")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
