"""Run a committed production snapshot without committing research drafts.

Standard library only: entry_point.sh loads this bootstrap with git show.
No automatic commits, pushes, resets, cleanup, API calls or DB calls here.
The selected committed child pipeline retains its own data safety checks.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import uuid

RECORDS = tuple(f"{line}/{name}.csv" for line in ("m6", "s26", "s27")
                for name in ("daily_log", "trades"))
OUTPUT_DIRS = ("reports", "backups", *(
    f"{line}/{name}" for line in ("m6", "s26", "s27")
    for name in ("signals", "plans")))


def clean_environment():
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in {
               "PYTHONPATH", "PYTHONHOME", "STOCK_REPRO_ALLOWED_DIRTY_PATHS"}}
    env.update(TZ="Asia/Shanghai", PYTHONUNBUFFERED="1", PYTHONNOUSERSITE="1",
               GIT_TERMINAL_PROMPT="0")
    return env


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, env=clean_environment(),
                          check=True, capture_output=True, text=True).stdout.strip()


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"运行记录必须是常规文件: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic_bytes(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    created = False
    try:
        with temporary.open("xb") as stream:
            created = True
            os.chmod(temporary, mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if created:
            temporary.unlink(missing_ok=True)


def save_journal(path, payload):
    atomic_bytes(path, (json.dumps(payload, ensure_ascii=False, indent=2)
                       + "\n").encode("utf-8"))


@contextmanager
def launch_lock(root):
    directory = root / "backups"
    if directory.is_symlink():
        raise RuntimeError("backups 不得是符号链接")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / ".production_execution.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError as exc:
            raise RuntimeError("已有已提交版本任务运行，拒绝并发启动") from exc
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        yield fd
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def require_snapshot_clean(snapshot, commit):
    if git(snapshot, "rev-parse", "HEAD") != commit:
        raise RuntimeError("执行检出的提交号不匹配；不自动重置")
    result = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=snapshot, env=clean_environment(), check=True, capture_output=True)
    blocked = []
    for record in os.fsdecode(result.stdout).split("\0"):
        if not record:
            continue
        status, path = record[:2], record[3:]
        if (status not in {" M", "M ", "MM"} or path not in RECORDS
                or (snapshot / path).is_symlink()):
            blocked.append(record)
    if blocked:
        raise RuntimeError("执行检出存在代码或未知改动，不自动覆盖: " + repr(blocked))


def prepare_snapshot(root, commit):
    cache = root / "backups" / "production_exec"
    if cache.resolve() != cache:
        raise RuntimeError("执行缓存路径不得经过符号链接")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    snapshot = cache / commit
    if snapshot.is_symlink():
        raise RuntimeError("执行检出不得是符号链接")
    if not snapshot.exists():
        pending = cache / (commit + ".preparing." + uuid.uuid4().hex)
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "clone", "--local",
             "--no-hardlinks", "--no-checkout", "--", str(root), str(pending)],
            check=True, env=clean_environment())
        git(pending, "-c", "core.hooksPath=/dev/null", "checkout", "--detach", commit)
        require_snapshot_clean(pending, commit)
        pending.rename(snapshot)
    require_snapshot_clean(snapshot, commit)
    if Path(git(snapshot, "rev-parse", "--absolute-git-dir")) != snapshot / ".git":
        raise RuntimeError("执行检出必须有独立 Git 元数据")

    # Trailing-slash .gitignore patterns do not ignore symlinked directories.
    # These exact output roots are ignored ONLY in this independent clone;
    # no source/config/test path or main-repository exclude file is changed.
    exclude = snapshot / ".git" / "info" / "exclude"
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    patterns = ["/" + name for name in OUTPUT_DIRS]
    extra = [name for name in patterns if name not in existing.splitlines()]
    if extra:
        atomic_bytes(exclude, (existing + "\n" + "\n".join(extra) + "\n").encode())
    for name in (*OUTPUT_DIRS, ".env"):
        source, destination = root / name, snapshot / name
        if name != ".env":
            if source.is_symlink() or source.resolve() != source:
                raise RuntimeError(f"输出根目录不得是符号链接: {source}")
            source.mkdir(parents=True, exist_ok=True)
        elif not source.exists():
            continue
        elif not source.is_file():
            raise RuntimeError(".env 必须是配置文件")
        if destination.is_symlink():
            if destination.readlink() != source:
                raise RuntimeError(f"执行目录链接目标不符: {destination}")
        elif destination.exists():
            raise RuntimeError(f"执行目录存在非预期路径，不自动删除: {destination}")
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(source, target_is_directory=name != ".env")
    require_snapshot_clean(snapshot, commit)
    return snapshot


def snapshot_records(root, snapshot, backup):
    before = {}
    for relative in RECORDS:
        source = root / relative
        before[relative] = digest(source)
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != before[relative]:
            raise RuntimeError("备份期间运行记录发生变化，拒绝继续")
        atomic_bytes(backup / relative, data)
        atomic_bytes(snapshot / relative, data, 0o644)
    return before


def sync_records(root, snapshot, before):
    conflicts = [name for name, expected in before.items()
                 if digest(root / name) != expected]
    if conflicts:
        raise RuntimeError("原运行记录发生并发修改，未回写；执行副本已保留: "
                           + ", ".join(conflicts))
    # Read and validate all generated files before the first original is touched.
    generated = {}
    for name in RECORDS:
        digest(snapshot / name)
        generated[name] = (snapshot / name).read_bytes()
    for name, data in generated.items():
        atomic_bytes(root / name, data, (root / name).stat().st_mode & 0o777)
    return {name: hashlib.sha256(data).hexdigest() for name, data in generated.items()}


def child_command(snapshot, args, python=None):
    python = python or sys.executable
    if args.recover:
        return [python, "-u", str(snapshot / "scripts/recover_daily_sources.py"),
                args.target_date, "--database", args.database,
                *(["--retries", "0", "--retry-delay", "0"]
                  if getattr(args, "late_recovery", False) else [])]
    command = [python, "-u", str(snapshot / "run_daily.py")]
    if args.target_date:
        command.append(args.target_date)
    command += ["--database", args.database]
    if getattr(args, "skip_four_sources", False):
        command.append("--skip-four-sources")
    for name in ("kpl_retries", "kpl_retry_delay"):
        value = getattr(args, name, None)
        if value is not None:
            command += ["--" + name.replace("_", "-"), str(value)]
    if args.check:
        command.append("--plan")
    return command


def load_late_policy(root, commit):
    # Like the bootstrap itself, load policy from Git, never a research draft.
    namespace = {"__name__":"committed_late_recovery_policy"}
    source = git(root, "show", commit + ":scripts/late_recovery_policy.py")
    exec(compile(source, "committed:late_recovery_policy.py", "exec"), namespace)
    return namespace["decision"]


def run_child(command, *, cwd, env, lock_fd, timeout=None):
    if timeout is None:
        return subprocess.run(command, cwd=cwd, env=env, pass_fds=(lock_fd,)).returncode
    process = subprocess.Popen(command, cwd=cwd, env=env, pass_fds=(lock_fd,),
                               start_new_session=True)
    try:
        return process.wait(timeout=timeout)
    except BaseException:
        # Kill the whole private group, not only the recovery wrapper: an export
        # child must not continue writing after its parent timed out.
        for signum in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, signum)
            except ProcessLookupError:
                pass
            if signum == signal.SIGTERM:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        process.wait()
        raise


def child_result(root, parent_id, database, commit, old_paths):
    matches = []
    directory = root / "reports" / "runs"
    for path in set(directory.glob("daily_*.json")) - old_paths:
        if path.is_symlink():
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(value, dict) or value.get("parent_run_id") != parent_id:
            continue
        if value.get("database") != database or value.get("git", {}).get("commit") != commit:
            raise RuntimeError("子流程运行记录的数据库或提交不一致")
        fields = ("run_id", "parent_run_id", "trade_date", "database", "kind",
                  "status", "missing_sources", "steps", "sources", "artifacts_status")
        result = {name:value[name] for name in fields if name in value}
        result.update(path=str(path), git_commit=commit)
        matches.append(result)
    if len(matches) > 1:
        raise RuntimeError("本次入口对应多个子流程记录，拒绝自动恢复判定")
    return matches[0] if matches else None


def run(root, commit, args):
    # Validate output parents before creating even the audit journal.
    for name in OUTPUT_DIRS:
        source = root / name
        if source.is_symlink() or source.resolve() != source:
            raise RuntimeError(f"输出根目录不得经过符号链接: {source}")
    with launch_lock(root) as lock_fd:
        if getattr(args, "late_recovery", False):
            selected = args.late_policy(root, args.database, recovery_only=True)
            if selected["action"] != "recover":
                print(f"晚间恢复跳过: {selected['reason']}", flush=True)
                return selected.get("exit_code", 0)
            args.target_date = selected["target_date"]
            args.recovery_of = selected["recovery_of"]
            args.recovery_attempt = selected["attempt"]
        run_id = uuid.uuid4().hex
        journal_path = root / "reports" / "runs" / f"committed_{run_id}.json"
        payload = dict(schema_version=1, kind="committed_pipeline_check" if args.check
                       else "committed_pipeline", run_id=run_id, commit=commit,
                       status="preparing", source_root=str(root),
                       target_date=args.target_date, database=args.database,
                       operation="recover" if args.recover else "daily",
                       scheduled=bool(getattr(args, "scheduled", False)),
                       late_recovery=bool(getattr(args, "late_recovery", False)),
                       pid=os.getpid(), started_at=datetime.now().astimezone().isoformat())
        if getattr(args, "late_recovery", False):
            payload.update(recovery_of=args.recovery_of,
                           recovery_attempt=args.recovery_attempt, timeout_seconds=600)
        save_journal(journal_path, payload)
        try:
            snapshot = prepare_snapshot(root, commit)
            payload["execution_root"] = str(snapshot)
            backup = root / "backups" / "production_exec_runs" / run_id / "before"
            before = snapshot_records(root, snapshot, backup)
            payload.update(runtime_before=before, records_backup=str(backup),
                           status="running")
            save_journal(journal_path, payload)
            env = clean_environment()
            env["STOCK_RUN_LOCK_DIR"] = str(root / "backups" / ".run_locks")
            env["STOCK_PARENT_RUN_ID"] = run_id
            command = child_command(snapshot, args)
            old_paths = set((root / "reports" / "runs").glob("daily_*.json"))
            print(f"生产执行提交: {commit}\n执行目录: {snapshot}\n运行记录: {journal_path}",
                  flush=True)
            # The child retains this lock if the bootstrap parent is terminated.
            code = run_child(command, cwd=snapshot, env=env, lock_fd=lock_fd,
                             timeout=600 if getattr(args, "late_recovery", False) else None)
            payload["child_exit_code"] = code
            details = child_result(root, run_id, args.database, commit, old_paths)
            if details:
                if args.target_date and details.get("trade_date") != args.target_date:
                    raise RuntimeError("子流程交易日与固定恢复日期不一致")
                payload["daily_result"] = details
                payload["target_date"] = details.get("trade_date")
            elif (getattr(args, "scheduled", False) and not args.check and code == 0):
                raise RuntimeError("子流程缺少关联运行记录，不得标记自动任务成功")
            if (getattr(args, "late_recovery", False) and code == 0
                    and (not details or details.get("kind") != "source_recovery"
                         or details.get("status") != "success"
                         or details.get("artifacts_status") != "validated"
                         or details.get("missing_sources") != [])):
                raise RuntimeError("晚间恢复缺少正式产物验收记录，不得标记成功")
            require_snapshot_clean(snapshot, commit)
            if code in (0, 2) and not args.check:
                payload["runtime_after"] = sync_records(root, snapshot, before)
            payload["status"] = ("check_passed" if args.check and code == 0
                                 else "success" if code == 0
                                 else "partial" if code == 2 else "failed")
        except BaseException as exc:
            payload.update(status="interrupted" if isinstance(exc, KeyboardInterrupt)
                           else "failed", error_type=type(exc).__name__,
                           error_detail=str(exc))
            save_journal(journal_path, payload)
            raise
        finally:
            payload["finished_at"] = datetime.now().astimezone().isoformat()
            save_journal(journal_path, payload)
        print(f"生产入口结束: {payload['status']} / exit={code}", flush=True)
        return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target_date", nargs="?")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--commit", help="固定完整提交 SHA；默认启动时 HEAD")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--recover", action="store_true", help="只补源并重建历史报告")
    parser.add_argument("--plan", action="store_true", help="只打印计划，不建检出、不连接数据源")
    parser.add_argument("--check", action="store_true", help="离线准备检出，运行已提交 run_daily --plan")
    parser.add_argument("--skip-four-sources", action="store_true")
    parser.add_argument("--kpl-retries", type=int)
    parser.add_argument("--kpl-retry-delay", type=float)
    parser.add_argument("--scheduled", action="store_true",
                        help="定时分流：晚间仅恢复当天已确认的缺源")
    parser.add_argument("--recover-pending", action="store_true",
                        help="仅检查晚间待恢复项；必须处于恢复窗口")
    args = parser.parse_args(argv)
    daily_options = (args.skip_four_sources or args.kpl_retries is not None
                     or args.kpl_retry_delay is not None)
    if daily_options and (args.recover or args.recover_pending or args.scheduled):
        parser.error("每日流程选项不能与恢复或定时模式混用")
    if ((args.kpl_retries is not None and args.kpl_retries < 0)
            or (args.kpl_retry_delay is not None and
                (not 0 <= args.kpl_retry_delay < float('inf')))):
        parser.error("重试次数和等待时间必须是非负有限值")
    if args.target_date:
        try:
            datetime.strptime(args.target_date, "%Y%m%d")
            if not re.fullmatch(r"\d{8}", args.target_date):
                raise ValueError()
        except ValueError:
            parser.error("交易日必须为有效 YYYYMMDD")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.database):
        parser.error("数据库名非法")
    if (args.check or args.recover) and not args.target_date:
        parser.error("--check/--recover 必须显式指定日期")
    if args.check and args.recover:
        parser.error("--check 与 --recover 不能同时使用")
    if (args.scheduled or args.recover_pending) and (args.check or args.recover or args.target_date):
        parser.error("定时/待恢复模式不能与显式日期、--check 或 --recover 混用")
    root = args.repo.resolve(strict=True)
    if Path(git(root, "rev-parse", "--show-toplevel")) != root:
        parser.error("--repo 必须是仓库根目录")
    commit = args.commit or git(root, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        parser.error("--commit 必须为完整提交 SHA")
    if git(root, "rev-parse", "--verify", commit + "^{commit}") != commit:
        parser.error("提交不可用")
    git(root, "cat-file", "-e", commit + ":scripts/run_committed_daily.py")
    if args.scheduled or args.recover_pending:
        policy = load_late_policy(root, commit)
        selected = policy(root, args.database, recovery_only=args.recover_pending)
        if args.plan:
            print(json.dumps(dict(commit=commit, scheduled_decision=selected,
                                  changes_git_history=False, connects_data_sources=False),
                             ensure_ascii=False))
            return 0
        if selected["action"] == "skip":
            print(f"定时恢复跳过: {selected['reason']}", flush=True)
            return selected.get("exit_code", 0)
        if selected["action"] == "recover":
            args.recover = True
            args.scheduled = True
            args.late_recovery = True
            args.late_policy = policy
            args.target_date = selected["target_date"]
    if args.plan:
        snapshot = root / "backups" / "production_exec" / commit
        print(json.dumps(dict(commit=commit, execution_root=str(snapshot),
                              command=child_command(snapshot, args),
                              changes_git_history=False, connects_data_sources=False),
                         ensure_ascii=False))
        return 0
    return run(root, commit, args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (RuntimeError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"生产入口拒绝继续: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
