"""Read-only policy for bounded same-day source recovery (no DB/API calls)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

SHANGHAI = timezone(timedelta(hours=8))
MAX_ATTEMPTS = 3
MIN_INTERVAL = timedelta(minutes=20)
TIMEOUT_SECONDS = 600
CORE_STEPS = frozenset({"update_today_all.py", "deep_fix_streak.py",
                        "update_valuation.py", "export_report.py"})
SOURCES = frozenset({"limit_list_d", "kpl_list", "kpl_concept_cons", "stk_auction"})


def local_now():
    return datetime.now(SHANGHAI)


def skip(reason):
    benign = {"outside_late_window", "late_window_closed", "no_same_day_primary",
              "primary_already_successful", "already_recovered",
              "minimum_interval_not_elapsed", "recovery_in_progress"}
    return {"action":"skip", "reason":reason, "exit_code":0 if reason in benign else 2}


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("journal timestamp must include timezone")
    return result.astimezone(SHANGHAI)


def source_gap(result):
    missing = result.get("missing_sources")
    return (isinstance(missing, list) and bool(missing)
            and all(isinstance(name, str) and name in SOURCES for name in missing)
            and len(missing) == len(set(missing)))


def retryable(result):
    sources = result.get("sources", [])
    return (isinstance(sources, list)
            and all(isinstance(source, dict) and source.get("retryable", True) is True
                    for source in sources))


def linked(parent, result, database):
    return (isinstance(result, dict)
            and isinstance(parent.get("commit"), str)
            and re.fullmatch(r"[0-9a-f]{40}", parent["commit"]) is not None
            and result.get("git_commit") == parent["commit"]
            and result.get("parent_run_id") == parent.get("run_id")
            and result.get("database") == database
            and result.get("trade_date") == parent.get("target_date"))


def decision(root, database, *, now=None, recovery_only=False):
    now = (now or local_now()).astimezone(SHANGHAI)
    minute = now.hour * 60 + now.minute
    if minute < 22 * 60 + 40:
        return skip("outside_late_window") if recovery_only else {
            "action":"daily", "reason":"primary_window"}
    if minute >= 23 * 60 + 45:
        return skip("late_window_closed")
    directory = Path(root) / "reports" / "runs"
    records = []
    for path in directory.glob("committed_*.json"):
        try:
            if path.is_symlink():
                raise ValueError("symlink journal")
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("invalid journal")
            started = timestamp(value["started_at"])
        except (OSError, ValueError, KeyError, TypeError):
            # Never fall back to an older pending run after a recent corrupt record.
            if (path.exists() and datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI)
                    .date() == now.date()):
                return skip("invalid_recent_journal")
            continue
        if (started.date() == now.date() and started <= now
                and value.get("database") == database
                and value.get("kind") == "committed_pipeline"):
            records.append((started, path.name, value))
    primaries = [item for item in records if item[2].get("operation") == "daily"
                 or (item[2].get("operation") == "recover"
                     and item[2].get("late_recovery") is False)]
    if not primaries:
        return skip("no_same_day_primary")
    primary_time, _, primary = max(primaries, key=lambda item:item[:2])
    if (not isinstance(primary.get("run_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", primary["run_id"])):
        return skip("invalid_primary_identity")
    if primary.get("status") != "partial":
        return skip("primary_already_successful" if primary.get("status") == "success"
                    else "primary_not_source_partial")
    result = primary.get("daily_result")
    recovery_seed = primary.get('operation') == 'recover'
    expected_kind = 'source_recovery' if recovery_seed else 'daily'
    if (not linked(primary, result, database) or result.get("status") != "partial"
            or result.get("kind", "daily") not in {expected_kind, None}
            or result.get("parent_run_id") != primary.get("run_id")
            or result.get("database") != database
            or not source_gap(result) or not retryable(result)):
        return skip("primary_has_no_retryable_source_gap")
    if recovery_seed and (result.get('kind') != 'source_recovery'
            or result.get('artifacts_status') != 'preview_validated'
            or result.get('missing_sources') != ['kpl_list']):
        return skip('recovery_seed_not_validated_preview')
    date = result.get("trade_date", "")
    try:
        if not re.fullmatch(r"\d{8}", date):
            raise ValueError()
        if datetime.strptime(date, "%Y%m%d").date() > now.date():
            raise ValueError()
    except (ValueError, TypeError):
        return skip("invalid_primary_trade_date")
    raw_steps = result.get("steps", [])
    if (not isinstance(raw_steps, list)
            or any(not isinstance(item, dict) or not isinstance(item.get("name"), str)
                   for item in raw_steps)):
        return skip("invalid_primary_steps")
    expected_steps = ({'recover_sources_and_rebuild_artifacts'} if recovery_seed else CORE_STEPS)
    if any(sum(item["name"] == name for item in raw_steps) != 1 for name in expected_steps):
        return skip("invalid_primary_steps")
    steps = {item.get("name"):item.get("status") for item in raw_steps}
    if any(steps.get(name) != ('partial' if recovery_seed else 'success')
           for name in expected_steps):
        return skip("core_steps_not_successful")
    attempts = [item for item in records
                if item[2].get("operation") == "recover"
                and item[2].get("late_recovery") is True
                and item[2].get("target_date") == date]
    after_primary = [item for item in attempts if item[0] >= primary_time]
    if after_primary:
        _, _, last = max(after_primary, key=lambda item:item[:2])
        if last.get("status") == "success":
            recovered = last.get("daily_result", {})
            verified = (linked(last, recovered, database)
                        and recovered.get("kind") == "source_recovery"
                        and recovered.get("status") == "success"
                        and recovered.get("artifacts_status") == "validated"
                        and recovered.get("missing_sources") == [])
            return skip("already_recovered" if verified else "invalid_recovery_success")
        if last.get("status") != "partial":
            return skip("recovery_in_progress" if last.get("status") in {"running", "preparing"}
                        else "previous_recovery_not_retryable")
        remaining = last.get("daily_result", {})
        if (not linked(last, remaining, database) or remaining.get("kind") != "source_recovery"
                or remaining.get("status") != "partial"
                or not source_gap(remaining) or not retryable(remaining)):
            return skip("previous_recovery_has_no_retryable_gap")
    if len(attempts) >= MAX_ATTEMPTS:
        return skip("attempt_limit_reached")
    if attempts and now - max(item[0] for item in attempts) < MIN_INTERVAL:
        return skip("minimum_interval_not_elapsed")
    return {"action":"recover", "reason":"late_source_gap", "target_date":date,
            "recovery_of":primary["run_id"], "attempt":len(attempts)+1,
            "missing_sources":result["missing_sources"],
            "timeout_seconds":TIMEOUT_SECONDS}
