import sys
import time
import os
import subprocess
import datetime
import argparse
import fcntl
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

# =========================================================
# 1. 路径修正 (修复找不到文件的核心)
# =========================================================
# 获取当前脚本 (run_daily.py) 所在的绝对路径
CURRENT_SCRIPT_PATH = os.path.abspath(__file__)

# 项目根目录 (stock_data)
# 因为 run_daily.py 就在 stock_data 下，所以取一次父目录即可
BASE_DIR = os.path.dirname(CURRENT_SCRIPT_PATH)

# 脚本目录 (stock_data/scripts)
SCRIPTS_DIR = os.path.join(BASE_DIR, 'scripts')

LIMIT_DETAILS_TIMEOUT = int(os.environ.get('LIMIT_DETAILS_TIMEOUT', '60'))
LIMIT_DETAILS_LOCAL_TIMEOUT = int(os.environ.get('LIMIT_DETAILS_LOCAL_TIMEOUT', '30'))

# 让四源发布链模块可被导入
sys.path.insert(0, SCRIPTS_DIR)

# =========================================================
# 2. 工具函数
# =========================================================
def run_script(script_name, description, allow_fail=False, args=None):
    """
    通用脚本执行函数
    :param script_name: 脚本文件名 (如 update_today_all.py)
    :param description: 任务描述
    :param allow_fail: 是否允许失败 (True=失败继续, False=失败终止)
    """
    print(f"\n{'='*60}")
    print(f"🚀 正在执行: {description}")
    print(f"{'='*60}")

    start_time = time.time()
    degraded = False

    # 拼接完整的脚本路径: stock_data/scripts/xxxx.py
    script_path = os.path.join(SCRIPTS_DIR, script_name)

    # 1. 检查文件是否存在
    if not os.path.exists(script_path):
        print(f"❌ 错误: 找不到文件 {script_path}")
        print(f"   (请确认文件是否在 {SCRIPTS_DIR} 目录下)")
        if not allow_fail:
            print("🚫 核心文件缺失，程序终止。")
            sys.exit(1)
        return False

    try:
        # 2. 调用子进程执行
        # cwd=BASE_DIR 确保子脚本在项目根目录下运行，避免相对路径报错
        command = [sys.executable, script_path, *(args or [])]
        try:
            subprocess.run(
                command,
                check=True,
                cwd=BASE_DIR,
                timeout=LIMIT_DETAILS_TIMEOUT if script_name == 'fetch_limit_details.py' else None,
            )
        except subprocess.TimeoutExpired:
            if script_name != 'fetch_limit_details.py':
                raise
            print("⚠️ BaoStock 涨停详情超时，改用本地推演继续。")
            degraded = True
            try:
                subprocess.run(
                    [*command, '--local-only'],
                    check=True,
                    cwd=BASE_DIR,
                    timeout=LIMIT_DETAILS_LOCAL_TIMEOUT,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                print(f"❌ 本地推演也失败: {e}")
                if not allow_fail:
                    sys.exit(1)
                return False
        elapsed = time.time() - start_time
        if degraded:
            print(f"⚠️ 降级完成（非完整口径）! (耗时: {elapsed:.1f}秒)")
        else:
            print(f"✅ 执行成功! (耗时: {elapsed:.1f}秒)")
        return "degraded" if degraded else True

    except subprocess.CalledProcessError as e:
        elapsed = time.time() - start_time
        print(f"❌ 执行失败! (耗时: {elapsed:.1f}秒)")
        if not allow_fail:
            print(f"🚫 核心环节失败 (Code: {e.returncode})，程序终止。")
            sys.exit(1)
        else:
            print("⚠️ 非核心环节，跳过继续...")
            return False

def get_smart_tasks(target_date=None, database='stock_db'):
    """
    根据日期智能生成任务清单
    """
    reference_date = (
        datetime.datetime.strptime(target_date, "%Y%m%d")
        if target_date
        else datetime.datetime.now()
    )
    weekday = reference_date.weekday() # 0=周一 ... 6=周日
    today_str = datetime.datetime.now().strftime("%Y-%m-%d")

    print(f"📅 今天是: {today_str} (星期{weekday + 1})")

    tasks = []

    # --- 1. 周期性维护 (周一抓新股) ---
    # 如果你还没有 update_basic.py，这步会报错。如果没有，请告诉我，我给你代码。
    if weekday == 0:
        tasks.append(("update_basic.py", "📅 [周一例行] 更新全市场股票列表 (IPO)", True, []))

    # --- 2. 每日核心数据 (行情+连板) ---
    date_args = [target_date] if target_date else []
    tasks.append(("update_today_all.py", "📥 [核心] 下载今日行情/资金/龙虎榜", False, date_args))

# --- 3. 涨停与情绪分析 (BaoStock + 本地推演) ---
    # 🔥 这里就是您要加的步骤！
    tasks.append(("deep_fix_streak.py", "🔧 [核心] 深度修正连板高度", False, date_args))

    tasks.append(("fetch_limit_details.py", "🕷️ [Step 3] 抓取涨停详情 (时间/量比)", True, date_args))

    # --- 3. 每日基本面数据 (v13.4 新增) ---
    tasks.append(("update_valuation.py", "💰 [核心] 更新每日估值 (PE/PB/市值)", False, date_args))

    # --- 4. 财报与报表策略 ---
    tasks.append(("update_fina.py", "📜 [后台] 检查是否有新财报发布", True,
                  ["--announcement-date", target_date] if target_date else []))

    tasks.append(("export_report.py", "📊 [产出] 生成游资复盘报表", False, date_args))
    tasks.append(("generate_ai_prompt.py", "🤖 [智能] 生成 AI 复盘提示词", True, date_args))

    # --- 5. 三线策略（M6 v2 冻结线 + S2-6 A线速翻倍研究线 + S2-7 BC1 探索线）---
    # run_strategy_daily_flow 需要 --date 参数；allow_fail=True 使策略环节失败
    # 不阻断数据流水线（如数据缺口日按设计停止），失败信息会醒目打印。
    strategy_args = ["--date", target_date] if target_date else []
    tasks.append(("run_strategy_daily_flow.py",
                  "📊 [策略] M6+A线+BC1 明日策略（三线 Excel）", True, strategy_args))

    tasks.append(("validate_daily_artifacts.py",
                  "🧪 [质量门] 校验复盘与三线工作簿", True,
                  ["--date", target_date] if target_date else []))

    # --- 6. A线 trades 回填（T+1 收盘后，幂等；每晚随 run_daily 自动跑）---
    tasks.append(("fill_s2_6_trades.py", "📥 [回填] A线 T+1 收盘后回填（幂等）", True,
                  ["--database", database]))

    # --- 7. M6 / BC1 trades 回填（T+1 收盘后，幂等；只读库，0 写生产）---
    tasks.append(("fill_m6_trades.py", "📥 [回填] M6 v2 T+1 收盘后回填（幂等）", True,
                  ["--database", database]))
    tasks.append(("fill_s2_7_trades.py", "📥 [回填] BC1 T+1 收盘后回填（幂等）", True,
                  ["--database", database]))

    # --- 8. 前向 regime 分桶观察（只读本地，0 连库；不判线/不改生产）---
    tasks.append(("regime_forward_tracker.py",
                  "🧭 [观察] 前向 regime 分桶追踪（只读本地）", True,
                  ["--index-history", "reports/index_regime_tags.csv",
                   "--output", "reports/regime_forward_tracker_latest.json"]))

    return tasks

def run_four_sources_step(
    target_date, database, *, kpl_retries=0, retry_delay_seconds=0,
    journal=None,
):
    """执行四源发布链（dry-run → prepare → backup → publish），失败不阻断流水线。"""
    print(f"\n{'='*60}")
    print(f"🚀 正在执行: 四源发布链（{target_date}）")
    print(f"{'='*60}")
    previous_allowed = os.environ.get("STOCK_REPRO_ALLOWED_DIRTY_PATHS")
    os.environ["STOCK_REPRO_ALLOWED_DIRTY_PATHS"] = ",".join(
        RUNNING_RECORD_FILES
    )
    try:
        from daily_four_sources import run_four_sources, default_runner
        statuses = run_four_sources(
            target_date, database, runner=default_runner,
            kpl_retries=kpl_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
    except Exception as exc:  # 引擎初始化/数据库不可达等
        print(f"❌ 四源发布链初始化失败: {exc}")
        return False
    finally:
        if previous_allowed is None:
            os.environ.pop("STOCK_REPRO_ALLOWED_DIRTY_PATHS", None)
        else:
            os.environ["STOCK_REPRO_ALLOWED_DIRTY_PATHS"] = previous_allowed
    ok = True
    for st in statuses:
        if journal is not None:
            journal.record_source(st)
        mark = {"ok": "✅", "skipped": "⏭️", "failed": "❌"}.get(
            st["status"], "❓")
        print(f"  {mark} {st['source']}: {st['detail']}")
        if st["status"] == "failed":
            ok = False
    return ok


def resolve_target_date(target_date, pro_factory=None):
    """显式日期校验后返回；未指定时自动推断最近已收盘交易日（方案 B）。

    pro_factory 供测试注入假 pro；默认走 runtime.get_tushare_pro()。
    推断失败（如 Tushare 日历不可达）时抛异常，由调用方给出明确指引。
    """
    if target_date:
        datetime.datetime.strptime(target_date, "%Y%m%d")
        print(f"🎯 指定交易日: {target_date}")
        return target_date
    from runtime import get_tushare_pro, latest_open_trade_date
    pro = (pro_factory or get_tushare_pro)()
    inferred = latest_open_trade_date(pro)
    print(f"🎯 未指定交易日，自动推断为最近已收盘交易日: {inferred}")
    return inferred




RUNNING_RECORD_FILES = [
    "m6/daily_log.csv", "m6/trades.csv",
    "s26/daily_log.csv", "s26/trades.csv",
    "s27/daily_log.csv", "s27/trades.csv",
]


def auto_commit_running_records():
    """四源 dry-run 要求干净工作树；运行记录每晚必变，先自动留痕。

    只提交运行记录文件，不碰其它未提交内容；无变化时不产生空提交。
    """
    import os as _os
    import datetime as _dt
    import subprocess as _sp
    existing = [f for f in RUNNING_RECORD_FILES
                if _os.path.exists(_os.path.join(BASE_DIR, f))]
    if not existing:
        return
    changed = _sp.run(
        ["git", "diff", "--quiet", "HEAD", "--", *existing], cwd=BASE_DIR
    ).returncode != 0
    if not changed:
        return
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    _sp.run(
        ["git", "commit", "-m", "chore: 运行记录自动留痕 %s" % stamp,
         "--", *existing],
        cwd=BASE_DIR, check=True,
    )


def require_matching_database(engine, database):
    """Prevent one run from splitting writes across two databases."""
    configured = getattr(engine.url, "database", None)
    if configured != database:
        raise RuntimeError(
            "数据库目标不一致：STOCK_DB_URL 指向 "
            f"{configured!r}，--database 指向 {database!r}；拒绝启动流水线"
        )


@contextmanager
def daily_run_lock(target_date, database, lock_dir=None):
    """同一数据库、同一交易日的本机进程互斥；进程退出后锁自动释放。"""
    directory = (lock_dir or os.environ.get("STOCK_RUN_LOCK_DIR")
                 or os.path.join(BASE_DIR, "backups", ".run_locks"))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    key = hashlib.sha256(f"{database}:{target_date}".encode()).hexdigest()[:16]
    path = os.path.join(directory, f"{target_date}_{key}.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError as exc:
            os.lseek(fd, 0, os.SEEK_SET)
            owner = os.read(fd, 80).decode(errors="replace").strip()
            raise RuntimeError(
                f"{target_date} 的 run_daily 已在运行（PID {owner or '未知'}）；拒绝并发执行"
            ) from exc
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def missing_four_sources(engine, target_date):
    """只读预检四源分区，缺失分区返回源名称。"""
    from daily_four_sources import FOUR_SOURCES, source_published
    return [item["source"] for item in FOUR_SOURCES
            if not source_published(engine, item["source"], target_date)]


def main():
    print(f"\n{'#'*60}")
    print("🔥 A股游资复盘流水线 v4.1 (路径修复版)")
    print(f"📂 项目根目录: {BASE_DIR}")
    print(f"📂 脚本目录: {SCRIPTS_DIR}")
    print(f"{'#'*60}\n")

    total_start = time.time()

    parser = argparse.ArgumentParser(
        description="A股游资复盘流水线：四源发布链 + 数据入库 + 复盘 Excel + 三线策略")
    parser.add_argument("target_date", nargs="?",
                        help="交易日 YYYYMMDD；留空则自动推断最近已收盘交易日"
                             "（四源链与三线策略使用同一日期）")
    parser.add_argument("--skip-four-sources", action="store_true",
                        help="跳过四源发布链（默认自动执行）")
    parser.add_argument("--database", default="stock_db",
                        help="四源 publish 与 trades 回填的目标数据库（默认 stock_db）")
    parser.add_argument(
        "--auto-commit-running-records", action="store_true",
        help="显式允许提交六个运行记录 CSV；默认不改变 Git 历史",
    )
    parser.add_argument(
        "--kpl-retries", type=int, default=2,
        help="kpl_list 空源时额外重试次数（默认 2）",
    )
    parser.add_argument(
        "--kpl-retry-delay", type=float, default=30,
        help="kpl_list 重试基础等待秒数，按次数线性退避（默认 30）",
    )
    parser.add_argument('--plan', action='store_true', help='仅打印执行计划，不入库、不提交 Git')
    args = parser.parse_args()

    # A manual invocation must use the same committed snapshot as the scheduler.
    # Only a child in the launcher's recorded execution directory runs in place.
    if not args.plan and not committed_child():
        if args.auto_commit_running_records:
            parser.error('隔离生产入口不自动提交运行记录；请移除 --auto-commit-running-records')
        return dispatch_committed(args)

    try:
        target_date = resolve_target_date(args.target_date)
    except Exception as exc:
        print(f"❌ 无法确定交易日: {exc}")
        print("   请显式指定：venv/bin/python run_daily.py <YYYYMMDD>")
        sys.exit(1)
    if args.plan:
        for script, description, allow_fail, child_args in get_smart_tasks(target_date, args.database):
            print(f'{script} {child_args}: {description}; optional={allow_fail}')
        return
    from pipeline_run import RunJournal
    journal = RunJournal(Path(BASE_DIR), target_date, args.database)
    try:
        with daily_run_lock(target_date, args.database):
            return execute_daily_pipeline(
                args, target_date, total_start, journal=journal,
            )
    except RuntimeError as exc:
        journal.finalize("failed")
        print(f"❌ 流水线未启动或被中止: {exc}")
        return 1
    except SystemExit:
        journal.finalize("failed")
        raise
    except Exception:
        journal.finalize("failed")
        raise


def committed_child():
    parent = os.environ.get('STOCK_PARENT_RUN_ID', '')
    lock_dir = os.environ.get('STOCK_RUN_LOCK_DIR', '')
    if not parent or not lock_dir or not parent.isalnum():
        return False
    root = Path(BASE_DIR).resolve()
    source = Path(lock_dir).resolve().parent.parent
    try:
        record = json.loads((source / 'reports' / 'runs' /
                             f'committed_{parent}.json').read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict):
        return False
    if not isinstance(record.get('commit'), str):
        return False
    return (record.get('run_id') == parent and record.get('status') == 'running'
            and record.get('execution_root') == str(root)
            and record.get('source_root') == str(source)
            and root == source / 'backups' / 'production_exec' / record.get('commit', ''))


def dispatch_committed(args):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('GIT_') and k not in {'PYTHONPATH', 'PYTHONHOME',
               'STOCK_REPRO_ALLOWED_DIRTY_PATHS', 'STOCK_PARENT_RUN_ID',
               'STOCK_RUN_LOCK_DIR'}}
    env.update(TZ='Asia/Shanghai', PYTHONUNBUFFERED='1')
    def committed_git(*parts):
        return subprocess.run(['git', *parts], cwd=BASE_DIR, env=env,
                              check=True, capture_output=True, text=True).stdout.strip()
    revision = committed_git('rev-parse', '--verify', 'HEAD^{commit}')
    bootstrap = committed_git('show', revision + ':scripts/run_committed_daily.py')
    command = [sys.executable, '-I', '-', '--repo', BASE_DIR, '--commit', revision,
               '--database', args.database]
    if args.target_date:
        command.append(args.target_date)
    if args.skip_four_sources:
        command.append('--skip-four-sources')
    command += ['--kpl-retries', str(args.kpl_retries),
                '--kpl-retry-delay', str(args.kpl_retry_delay)]
    print('🔒 手动入口转入已提交版本隔离执行；研究草稿保留原样。', flush=True)
    return subprocess.run(command, input=bootstrap, text=True, cwd=BASE_DIR,
                          env=env).returncode


def execute_daily_pipeline(args, target_date, total_start, journal=None):
    from runtime import get_engine, latest_stored_trade_date
    from business_rules import require_previous_partition
    daily_engine = get_engine()
    require_matching_database(daily_engine, args.database)
    if target_date < latest_stored_trade_date(daily_engine):
        raise RuntimeError('历史日期请走隔离回放与连续重算，run_daily 禁止单日覆盖旧行情')
    with daily_engine.connect() as conn:
        require_previous_partition(conn, target_date)
    task_list = get_smart_tasks(target_date, args.database)

    print(f"📋 今日待执行任务数: {len(task_list)}\n")

    failed_optional = []

    if not args.skip_four_sources and args.auto_commit_running_records:
        try:
            auto_commit_running_records()
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f'⚠️ 运行记录留痕失败，继续核心数据任务: {exc}')
            failed_optional.append('运行记录留痕')
    elif not args.skip_four_sources:
        print("⏭️ 未启用 --auto-commit-running-records，不自动修改 Git 历史")


    # 预检只读；缺源不阻断行情/报表。仅 kpl_list 缺席时，策略可走既有预览口径。
    before = missing_four_sources(daily_engine, target_date)
    print(f"🔎 四源预检：{'缺失 ' + ', '.join(before) if before else '当日分区齐全'}")
    if args.skip_four_sources:
        print("⏭️ 四源发布链：按参数跳过")
        remaining = before
        four_sources_ok = True
    else:
        source_timer = journal.time_step("four_sources") if journal else None
        four_sources_ok = run_four_sources_step(
            target_date, args.database,
            kpl_retries=getattr(args, "kpl_retries", 0),
            retry_delay_seconds=getattr(args, "kpl_retry_delay", 0),
            journal=journal,
        )
        if source_timer:
            source_timer.finish("success" if four_sources_ok else "partial")
        remaining = missing_four_sources(daily_engine, target_date)
    if not four_sources_ok:
        failed_optional.append("四源发布链")
    if remaining:
        print(f"⚠️ 四源仍缺: {', '.join(remaining)}；核心数据继续，策略按缺口规则处理")
        failed_optional.append(f"四源缺口（{', '.join(remaining)}）")

    for script, desc, allow_fail, child_args in task_list:
        step_timer = journal.time_step(script) if journal else None
        try:
            result = run_script(script, desc, allow_fail, child_args)
        except BaseException as exc:
            if step_timer:
                step_timer.finish("failed", type(exc).__name__)
            raise
        if step_timer:
            step_timer.finish(
                "degraded" if result == "degraded"
                else "success" if result else "failed"
            )
        if result == "degraded":
            failed_optional.append(f"{script}（降级口径）")
        elif not result and allow_fail:
            failed_optional.append(script)

    total_time = time.time() - total_start
    print(f"\n{'='*60}")
    if failed_optional:
        print(f"⚠️ 流水线部分完成！耗时: {total_time/60:.1f} 分钟")
        print(f"⚠️ 未完成或降级环节: {', '.join(failed_optional)}")
        status = 2
        manifest_status = "partial"
    else:
        print(f"🎉 流水线完整成功！耗时: {total_time/60:.1f} 分钟")
        status = 0
        manifest_status = "success"
    print("📂 已生成产物请查看 reports 文件夹。")
    print("🧭 regime 前向观察: reports/regime_forward_tracker_latest.json")
    if journal:
        journal.finalize(manifest_status, remaining)
        print(f"🧾 运行清单: {journal.path}")
    print(f"{'='*60}")
    return status

if __name__ == "__main__":
    sys.exit(main())
