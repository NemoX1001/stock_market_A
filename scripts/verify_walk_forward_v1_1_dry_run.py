"""独立验收 walk-forward v1.1 对比报告 dry-run 落盘资产。

设计依据：docs/WALK_FORWARD_V1_REPORT_DESIGN.md、docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md
与 schemas/walk_forward_v1_1.json。本脚本只读、无写库入口；从 gzip CSV 逐行复算
行哈希（复刻构建器 hash_series 的内存值格式化规则：数值 %.10g、bool→1/0、
缺失→""）、业务键、D+1 回放撮合（止损触发/保守成交/一字板/熔断/空仓/sleeve
轮换）、母样本收益、滚动窗口稳定性、分组绩效与父协议 §6 六项门禁，不信任清单
声明。工作树必须干净，且报告提交（git_commit）下的构建脚本/计算模块/契约哈希
与清单一致（以哈希绑定，而非 HEAD 相等），候选构建器冻结件以契约
frozen_binding 与候选清单哈希双重绑定。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd

from limit_list_d_publication import sha256
from runtime import PROJECT_ROOT


SCRIPT_PATH = Path(__file__).resolve()
BUILD_PATH = PROJECT_ROOT / "scripts" / "run_walk_forward_v1_1_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "walk_forward_v1_1.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v1_1.json"
EXPECTED_MODE = "walk_forward_v1_1_report"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CHUNK_SIZE = 100_000

FILES = {
    "pool_survey.csv.gz": ("pool_survey", ["trade_date", "ts_code"]),
    "survey_summary.csv.gz": ("survey_summary", ["summary_type", "summary_key"]),
    "rolling_windows.csv.gz": ("rolling_windows", ["window_id"]),
    "group_performance.csv.gz": ("group_performance", ["dim", "group"]),
    "trades.csv.gz": ("trades", ["trade_date", "ts_code"]),
    "equity.csv.gz": ("equity", ["trade_date"]),
    "gates.csv.gz": ("gates", ["gate_id"]),
}

BOOL_CSV_COLUMNS = {
    "pool_survey.csv.gz": {
        "event_conflict", "source_gap", "excluded", "is_top2",
        "max_is_top3_u_member", "concept_missing_penalty_applied",
        "has_d1_price", "d1_one_word_up",
        "d1_one_word_down", "corporate_action_unresolved",
    },
    "trades.csv.gz": {
        "one_word_limit_up_unbuyable", "one_word_limit_down_unsellable",
        "no_d1_price", "corporate_action_unresolved", "held_over",
        "executable", "circuit_breaker_skip",
    },
    "equity.csv.gz": {"circuit_breaker_active"},
    "gates.csv.gz": {"passed"},
}

NUMERIC_SCORE_COLUMNS = (
    "score_event", "score_theme", "score_fund", "score_market",
    "score_auction",
)
VALID_PRIMARY_SOURCES = ("limit_list_d", "kpl_list")
VALID_EXIT_REASONS = ("", "stop_loss", "d2_close")
VALID_LOCKOUT_REASONS = (
    "lockout_consecutive_stop_loss_3", "lockout_monthly_drawdown_12pct",
)
VALID_EQUITY_BREAKER_REASONS = (
    "consecutive_stop_loss_3", "monthly_drawdown_12pct",
)


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError(f"JSON 顶层必须是对象: {path}")
    return payload


def require_mode(path: Path, expected: int) -> None:
    actual = stat.S_IMODE(path.stat().st_mode)
    if actual != expected:
        raise RuntimeError(
            f"权限不合规: {path} 为 {oct(actual)}，预期 {oct(expected)}"
        )


def load_contract(path: Path | None = None) -> dict[str, Any]:
    target = CONTRACT_PATH if path is None else path
    payload = read_json(target)
    if payload.get("schema_version") != 1:
        raise RuntimeError("walk_forward 契约版本不是 1")
    return payload


def _blob_sha(commit: str, relative: str) -> str:
    blob = subprocess.run(
        ["git", "show", f"{commit}:{relative}"],
        cwd=PROJECT_ROOT, capture_output=True,
    )
    if blob.returncode != 0:
        raise RuntimeError(f"提交 {commit} 中缺少 {relative}")
    return hashlib.sha256(blob.stdout).hexdigest()


def verify_environment(manifest: dict[str, Any]) -> tuple[str, str]:
    """校验工作树、报告提交与候选冻结提交绑定。返回 (git_commit, frozen_commit)。"""
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝执行冻结资产验收")
    git_commit = manifest.get("git_commit")
    frozen_commit = manifest.get("frozen_commit")
    if manifest.get("git_dirty") is not False:
        raise RuntimeError("dry-run git_dirty 标记不合规")
    for label, value in (("git_commit", git_commit), ("frozen_commit", frozen_commit)):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise RuntimeError(f"清单 {label} 格式不合规")
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{value}^{{commit}}"],
            cwd=PROJECT_ROOT, capture_output=True,
        )
        if exists.returncode != 0:
            raise RuntimeError(f"清单 {label} {value} 不存在于仓库")
    for relative, expected, label in (
        ("scripts/run_walk_forward_v1_1_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/walk_forward_v1_1.py",
         manifest.get("core_sha256"), "计算模块"),
        ("schemas/walk_forward_v1_1.json",
         manifest.get("contract_sha256"), "研究契约"),
    ):
        if _blob_sha(git_commit, relative) != expected:
            raise RuntimeError(f"报告提交中的{label}哈希与清单不一致")
        if sha256(PROJECT_ROOT / relative) != expected:
            raise RuntimeError(f"本地{label} SHA-256 与清单不一致")
    return git_commit, frozen_commit


def rebuild_row_hash(frame: pd.DataFrame, columns: list[str],
                     bool_columns: set[str]) -> pd.Series:
    """从 CSV 字符串帧重建构建器内存 fmt 文本并复算 row_hash。

    复刻 run_walk_forward_dry_run.write_csv_gz -> walk_forward.hash_series：
    内存值经 _fmt 后以 "|" 连接并 sha256。CSV 读回文本与内存值差异在此归一化：
    - 数值文本按 %.10g 格式化（整值浮点 "1.0" -> "1"、大数进科学计数法）；
    - bool 列 "True"/"False" -> "1"/"0"；
    - 空串与 None 均为 ""（float nan 写为空串后保持空）。
    """
    if frame.empty:
        return pd.Series([], dtype=object, index=frame.index)
    out = frame[columns].copy()
    for column in bool_columns:
        if column in out:
            out[column] = out[column].replace({"True": "1", "False": "0"})
    for column in columns:
        if column in bool_columns:
            continue
        numeric = pd.to_numeric(out[column], errors="coerce")
        formatted = numeric.map(
            lambda value: "" if pd.isna(value) else f"{value:.10g}"
        )
        out[column] = formatted.mask(numeric.isna(), out[column])
    text = out.agg("|".join, axis=1)
    return text.map(
        lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()
    )


def _to_float(value: str) -> float | None:
    return None if value == "" else float(value)


def _to_bool(value: str) -> bool | None:
    return None if value == "" else value == "True"


def _mean_round(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def _median_round(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    result = (ordered[middle] if len(ordered) % 2
              else (ordered[middle - 1] + ordered[middle]) / 2.0)
    return round(result, 6)


def _quantile_round(series: pd.Series, quantile: float) -> float | None:
    """复刻 walk_forward._quantile_of（对 pandas Series 的线性插值分位）。"""
    values = series.dropna().tolist()
    if not values:
        return None
    ordered = sorted(values)
    position = quantile * (len(ordered) - 1)
    low = int(math.floor(position))
    high = int(math.ceil(position))
    if low == high:
        return round(ordered[low], 6)
    fraction = position - low
    return round(ordered[low] * (1 - fraction) + ordered[high] * fraction, 6)


def _safe_corr(x: pd.Series, y: pd.Series) -> float | None:
    """复刻 walk_forward._safe_corr：任一序列方差为 0 时返回 None。"""
    if x.nunique(dropna=True) < 2 or y.nunique(dropna=True) < 2:
        return None
    value = x.corr(y)
    return None if value is None or math.isnan(value) else round(value, 6)


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


# ---------------------------------------------------------------------------
# 业务不变量
# ---------------------------------------------------------------------------

def check_pool_survey(frame: pd.DataFrame,
                      weights: dict[str, float],
                      penalty: float = 0.0) -> int:
    bad = 0
    for column in frame.columns:
        if column in BOOL_CSV_COLUMNS["pool_survey.csv.gz"]:
            bad += int(frame[column].isin(["True", "False"]).eq(False).sum())
    bad += int(frame["primary_source"].isin(VALID_PRIMARY_SOURCES)
               .eq(False).sum())
    for column in NUMERIC_SCORE_COLUMNS:
        score = pd.to_numeric(frame[column], errors="coerce")
        bad += int(score.isna().sum() + ((score < 0) | (score > 1)).sum())
    total = pd.to_numeric(frame["total_score"], errors="coerce")
    weighted = (
        weights["event"] * pd.to_numeric(frame["score_event"], errors="coerce")
        + weights["theme"] * pd.to_numeric(frame["score_theme"], errors="coerce")
        + weights["fund"] * pd.to_numeric(frame["score_fund"], errors="coerce")
        + weights["market"] * pd.to_numeric(frame["score_market"], errors="coerce")
        + weights.get("auction", 0.0)
        * pd.to_numeric(frame["score_auction"], errors="coerce")
    )
    penalized = frame["concept_missing_penalty_applied"].eq("True")
    expected_total = weighted.mask(penalized, weighted - penalty).round(6)
    bad += int((expected_total != total).sum())

    excluded = frame["excluded"].eq("True")
    is_top2 = frame["is_top2"].eq("True")
    rank = frame["rank_in_day"]
    bad += int((excluded & is_top2).sum())
    bad += int((~excluded & rank.eq("")).sum())
    bad += int((excluded & rank.ne("")).sum())
    ranks = pd.to_numeric(rank[~excluded], errors="coerce")
    bad += int((ranks < 1).sum())
    bad += int((is_top2 & ranks.ne(1) & ranks.ne(2)).sum())

    has_d1 = frame["has_d1_price"].eq("True")
    flags = frame[["d1_one_word_up", "d1_one_word_down",
                   "corporate_action_unresolved"]].eq("True").any(axis=1)
    bad += int((flags & ~has_d1).sum())
    has_mother = frame["mother_net_return"].ne("")
    bad += int((has_mother & excluded).sum())
    bad += int((has_mother & ~has_d1).sum())
    return bad


def check_trades(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    params = contract["execution"]
    cost = float(params["cost_bps"]) / 10000.0
    stop_pct = float(params["stop_loss_pct"])
    slip = float(params["stop_slippage"])
    bad = 0
    flags = [column for column in BOOL_CSV_COLUMNS["trades.csv.gz"]]
    disqualifying = [column for column in flags if column != "executable"]
    for column in flags:
        bad += int(frame[column].isin(["True", "False"]).eq(False).sum())
    bad += int(frame["exit_reason"].isin(VALID_EXIT_REASONS).eq(False).sum())
    bad += int(frame["skipped_reason"].isin(
        ["", *VALID_LOCKOUT_REASONS]).eq(False).sum())
    sleeve_values = frame["sleeve"].replace("", float("nan"))
    sleeve_num = pd.to_numeric(sleeve_values, errors="coerce")
    bad += int((sleeve_num.dropna().isin([0.0, 1.0]).eq(False)).sum())

    executable = frame["executable"].eq("True")
    any_flag = frame[disqualifying].eq("True").any(axis=1)
    bad += int((executable & any_flag).sum())
    bad += int((~executable & ~any_flag).sum())
    bad += int((executable & frame["skipped_reason"].ne("")).sum())
    bad += int((~executable & frame["exit_reason"].ne("")).sum())

    entered = frame["sleeve"].ne("")
    for column in ("d1_open", "d1_low", "entry_price", "stop_trigger_price"):
        bad += int((entered & frame[column].eq("")).sum())
    bad += int((~entered & frame[["d1_open", "d1_low"]].ne("").any(axis=1))
               .sum())

    skip = frame["circuit_breaker_skip"].eq("True")
    bad += int((skip & frame["sleeve"].ne("")).sum())
    bad += int((skip & frame["skipped_reason"].eq("")).sum())
    bad += int((skip & frame["skipped_reason"].str.startswith(
        "lockout_").eq(False)).sum())

    unbuyable = frame["one_word_limit_up_unbuyable"].eq("True")
    bad += int((unbuyable & frame["sleeve"].ne("")).sum())
    bad += int((unbuyable & frame["d1_open"].ne("")).sum())

    held = frame["held_over"].eq("True")
    bad += int((held & ~frame["one_word_limit_down_unsellable"].eq("True"))
               .sum())
    bad += int((held & executable).sum())

    d1_open = pd.to_numeric(frame["d1_open"], errors="coerce")
    d1_low = pd.to_numeric(frame["d1_low"], errors="coerce")
    trigger = pd.to_numeric(frame["stop_trigger_price"], errors="coerce")
    exit_price = pd.to_numeric(frame["exit_price"], errors="coerce")
    gross = pd.to_numeric(frame["gross_return"], errors="coerce")
    net = pd.to_numeric(frame["net_return"], errors="coerce")
    expected_trigger = (d1_open * (1.0 - stop_pct)).round(6)
    bad += int((entered & (trigger != expected_trigger)).sum())

    stop = executable & frame["exit_reason"].eq("stop_loss")
    if stop.any():
        stop_open = d1_open[stop]
        stop_low = d1_low[stop]
        stop_trigger = trigger[stop]
        stop_exit = exit_price[stop]
        stop_gross = gross[stop]
        bad += int((frame.loc[stop, "exit_date"]
                    != frame.loc[stop, "d1_trade_date"]).sum())
        fill_cmp = pd.concat([
            stop_trigger * (1.0 - slip), stop_low
        ], axis=1).min(axis=1)
        fill_diff = (fill_cmp - stop_exit).abs()
        fill_rel = fill_diff / stop_exit.abs().replace(0, float("nan"))
        bad += int((fill_diff > 1e-5).sum())
        bad += int((fill_rel.fillna(0) > 1e-4).sum())
        gross_cmp = stop_exit / stop_open - 1.0
        gross_diff = (gross_cmp - stop_gross).abs()
        gross_rel = gross_diff / stop_gross.abs().replace(0, float("nan"))
        bad += int((gross_diff > 1e-5).sum())
        bad += int((gross_rel.fillna(0) > 1e-4).sum())

    d2 = executable & frame["exit_reason"].eq("d2_close")
    if d2.any():
        bad += int((frame.loc[d2, "exit_date"]
                    <= frame.loc[d2, "d1_trade_date"]).sum())
    bad += int((executable & ((gross - cost).round(6) != net)).sum())

    sleeve_rows = frame.loc[entered].sort_values(
        ["d1_trade_date", "ts_code"], kind="stable"
    )
    sleeve_seq = pd.to_numeric(sleeve_rows["sleeve"], errors="coerce").tolist()
    bad += int(any(
        float(value) != float(index % 2)
        for index, value in enumerate(sleeve_seq)
    ))
    return bad


def check_equity(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    bad = 0
    bad += int(frame["circuit_breaker_active"].isin(["True", "False"])
               .eq(False).sum())
    bad += int(frame["circuit_breaker_reason"].isin(
        ["", *VALID_EQUITY_BREAKER_REASONS]).eq(False).sum())
    active = frame["circuit_breaker_active"].eq("True")
    bad += int((active != frame["circuit_breaker_reason"].ne("")).sum())
    bad += int(frame["circuit_breaker_active"].eq("True")
               .sum() != frame["circuit_breaker_reason"].ne("").sum())

    s0 = pd.to_numeric(frame["sleeve0_value"], errors="coerce")
    s1 = pd.to_numeric(frame["sleeve1_value"], errors="coerce")
    account = pd.to_numeric(frame["account_equity"], errors="coerce")
    daily = pd.to_numeric(frame["daily_return"], errors="coerce")
    drawdown = pd.to_numeric(frame["drawdown"], errors="coerce")
    n_open = pd.to_numeric(frame["n_open_positions"], errors="coerce")
    bad += int((account.isna() | s0.isna() | s1.isna() | daily.isna()
                | drawdown.isna() | n_open.isna()).sum())
    bad += int((n_open < 0).sum())
    mean_cmp = (s0 + s1) / 2.0
    bad += int(((mean_cmp - account).abs() > 1e-5).sum())
    daily_cmp = account / account.shift(1) - 1.0
    daily_cmp.iloc[0] = 0.0
    bad += int(((daily_cmp - daily).abs() > 1e-5).sum())
    dd_cmp = account / account.cummax() - 1.0
    # 构建器用未舍入净值序列计算回撤后再 round(6)，验收器只能用已 round(6) 的
    # account_equity 复算，舍入边界可能产生 ~1e-6 级偏差；容差与 daily/mean 一致
    # 取 1e-5（v1.1 实测边界行偏差 1.1e-6）。
    bad += int(((dd_cmp - drawdown).abs() > 1e-5).sum())
    first = frame.iloc[0]
    bad += int(first["account_equity"] != "1.0")
    bad += int(first["daily_return"] != "0.0")
    bad += int(first["circuit_breaker_active"] != "False")
    bad += int(first["n_open_positions"] != "0")
    return bad


# ---------------------------------------------------------------------------
# 聚合重算
# ---------------------------------------------------------------------------

def recompute_mother_stats(pool: pd.DataFrame) -> dict[str, Any]:
    eligible = pool[pool["excluded"] == "False"]
    returns = pd.to_numeric(eligible["mother_net_return"].replace(
        "", float("nan")), errors="coerce").dropna().tolist()
    return {
        "n": len(returns),
        "mean": _mean_round(returns),
        "median": _median_round(returns),
        "p10": _quantile_round(pd.Series(returns, dtype="float64"), 0.10),
    }


def recompute_rolling_windows(
    pool: pd.DataFrame, trades: pd.DataFrame, calendar: list[str],
    contract: dict[str, Any],
) -> pd.DataFrame:
    length = int(contract["window"]["length_trading_days"])
    step = int(contract["window"]["step_trading_days"])
    eligible = pool[pool["excluded"] == "False"].copy()
    for column in ("score_event", "score_theme", "score_fund", "score_market",
                   "score_auction", "total_score", "mother_net_return"):
        eligible[column] = pd.to_numeric(
            eligible[column].replace("", float("nan")), errors="coerce"
        )
    executable_by_date = set(
        trades.loc[trades["executable"] == "True", "trade_date"]
    )
    rows: list[dict[str, Any]] = []
    for window_id, start in enumerate(
            range(0, len(calendar) - length + 1, step)):
        end = start + length
        days = set(calendar[start:end])
        win = eligible[eligible["trade_date"].isin(days)]
        mother_returns = win["mother_net_return"].dropna().tolist()
        top2_rows = win[win["is_top2"] == "True"]
        top2_returns = top2_rows["mother_net_return"].dropna().tolist()
        mean_mother = (sum(mother_returns) / len(mother_returns)
                       if mother_returns else None)
        mean_top2 = (sum(top2_returns) / len(top2_returns)
                     if top2_returns else None)
        corr: dict[str, float | None] = {"event": None, "theme": None,
                                          "fund": None, "market": None,
                                          "auction": None}
        pairs = win.dropna(subset=["mother_net_return"])
        if len(pairs) >= 3:
            for name in ("event", "theme", "fund", "market", "auction"):
                corr[name] = _safe_corr(
                    pd.to_numeric(pairs[f"score_{name}"], errors="coerce"),
                    pd.to_numeric(pairs["mother_net_return"], errors="coerce"),
                )
        rows.append({
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[end - 1],
            "n_trading_days": length,
            "n_eligible": int(len(win)),
            "n_top2": int((win["is_top2"] == "True").sum()),
            "n_mother_executable": len(mother_returns),
            "n_top1_executable": sum(
                1 for date in days if date in executable_by_date
            ),
            "mean_score_event": _mean_round(win["score_event"].tolist()),
            "mean_score_theme": _mean_round(win["score_theme"].tolist()),
            "mean_score_fund": _mean_round(win["score_fund"].tolist()),
            "mean_score_market": _mean_round(win["score_market"].tolist()),
            "mean_score_auction": _mean_round(win["score_auction"].tolist()),
            "total_score_p25": _quantile_round(win["total_score"], 0.25),
            "total_score_p50": _quantile_round(win["total_score"], 0.50),
            "total_score_p75": _quantile_round(win["total_score"], 0.75),
            "mother_mean_net": mean_mother,
            "mother_median_net": _median_round(mother_returns),
            "top2_mean_net": mean_top2,
            "discrimination_gap": (
                round(mean_top2 - mean_mother, 6)
                if mean_top2 is not None and mean_mother is not None else None
            ),
            "corr_event": corr["event"],
            "corr_theme": corr["theme"],
            "corr_fund": corr["fund"],
            "corr_market": corr["market"],
            "corr_auction": corr["auction"],
        })
    return pd.DataFrame(rows)


def _market_state(cum20: float | None, contract: dict[str, Any]) -> str:
    if cum20 is None:
        return "unknown"
    up = float(contract["benchmarks"]["market_state_up_threshold_pct"])
    down = float(contract["benchmarks"]["market_state_down_threshold_pct"])
    if cum20 >= up:
        return "up"
    if cum20 <= down:
        return "down"
    return "range"


def _cum20_map(market_summary: pd.DataFrame,
               calendar: list[str]) -> dict[str, float | None]:
    by_date = {
        str(row.trade_date): _to_float(row.sh_index_pct)
        for row in market_summary.itertuples(index=False)
    }
    missing = [date for date in calendar if date not in by_date]
    if missing:
        raise RuntimeError(f"市场摘要缺少交易日: {missing[:5]}")
    out: dict[str, float | None] = {}
    window: list[float] = []
    for date in calendar:
        pct = by_date[date]
        window.append(0.0 if pct is None else pct)
        if len(window) > 20:
            window.pop(0)
        if pct is None and not any(value is not None for value in window):
            out[date] = None
        else:
            out[date] = round(sum(
                value for value in window if value is not None
            ), 6)
    return out


def recompute_group_performance(
    pool: pd.DataFrame, trades: pd.DataFrame, market_summary: pd.DataFrame,
    calendar: list[str], contract: dict[str, Any],
) -> pd.DataFrame:
    eligible = pool[pool["excluded"] == "False"].copy()
    eligible["circ_mv_yi"] = pd.to_numeric(
        eligible["circ_mv_yi"].replace("", float("nan")), errors="coerce"
    )
    circ_values = eligible["circ_mv_yi"].dropna().tolist()
    q33 = _quantile_round(pd.Series(circ_values, dtype="float64"), 0.333) \
        if circ_values else None
    q66 = _quantile_round(pd.Series(circ_values, dtype="float64"), 0.666) \
        if circ_values else None
    circ_by_key: dict[tuple[str, str], float | None] = {}
    for row in pool.itertuples(index=False):
        circ_by_key[(row.trade_date, row.ts_code)] = _to_float(row.circ_mv_yi)

    def circ_group(value: float | None) -> str:
        if value is None or q33 is None or q66 is None:
            return "missing"
        if value <= q33:
            return "tercile_1"
        if value <= q66:
            return "tercile_2"
        return "tercile_3"

    cum20 = _cum20_map(market_summary, calendar)
    executable = trades[trades["executable"] == "True"].copy()
    executable["net_return"] = pd.to_numeric(
        executable["net_return"], errors="coerce"
    )

    def group_of(row: Any, dim: str) -> str:
        if dim == "month":
            return str(row.trade_date)[:6]
        if dim == "market_state":
            return _market_state(cum20.get(str(row.trade_date)), contract)
        if dim == "circ_tercile":
            return circ_group(circ_by_key.get((row.trade_date, row.ts_code)))
        raise ValueError(f"未知分组维度: {dim}")

    rows: list[dict[str, Any]] = []
    for dim in ("month", "market_state", "circ_tercile"):
        buckets: dict[str, list[float]] = {}
        for row in executable.itertuples(index=False):
            buckets.setdefault(group_of(row, dim), []).append(
                float(row.net_return)
            )
        total = sum(value for values in buckets.values() for value in values)
        for group in sorted(buckets):
            values = buckets[group]
            group_sum = sum(values)
            rows.append({
                "dim": dim,
                "group": group,
                "n_trades": len(values),
                "mean_net": _mean_round(values),
                "median_net": _median_round(values),
                "sum_net": round(group_sum, 6),
                "share_of_total": (
                    round(group_sum / total, 6) if total else None
                ),
            })
    return pd.DataFrame(rows)


def recompute_gates(
    trades: pd.DataFrame, equity: pd.DataFrame, group_rows: pd.DataFrame,
    mother_stats: dict[str, Any], contract: dict[str, Any],
) -> list[dict[str, Any]]:
    gates_cfg = contract["gates"]
    executable = trades[trades["executable"] == "True"]
    net_returns = pd.to_numeric(executable["net_return"],
                                errors="coerce").dropna().tolist()
    mean_net = sum(net_returns) / len(net_returns) if net_returns else None
    median_net = _median_round(net_returns)
    gate1_value = (
        f"mean={mean_net:.6f} median={median_net:.6f}"
        if mean_net is not None else "no_executable_trades"
    )
    gates: list[dict[str, Any]] = [{
        "gate_id": "g1_mean_median_positive",
        "name": "成本后平均收益与中位收益均大于 0",
        "threshold": "mean>0 and median>0",
        "value": gate1_value,
        "passed": bool(
            net_returns and mean_net is not None and mean_net > 0
            and median_net is not None and median_net > 0
        ),
        "evidence": f"executable_trades={len(net_returns)}",
    }]

    drawdowns = pd.to_numeric(equity["drawdown"], errors="coerce")
    max_drawdown = min(drawdowns) if not drawdowns.isna().all() else None
    gates.append({
        "gate_id": "g2_max_drawdown",
        "name": "Top1 双资金槽最大回撤不超过 15%",
        "threshold": f"drawdown >= -{gates_cfg['max_drawdown_pct']}",
        "value": (f"max_drawdown={max_drawdown:.6f}"
                  if max_drawdown is not None else "no_equity"),
        "passed": bool(
            max_drawdown is not None
            and max_drawdown >= -float(gates_cfg["max_drawdown_pct"])
        ),
        "evidence": f"equity_days={len(equity)}",
    })

    ordered = sorted(net_returns)
    p10 = _quantile_round(pd.Series(ordered, dtype="float64"), 0.10) \
        if ordered else None
    anchor = float(contract["benchmarks"]["legacy_worst_decile_anchor"])
    threshold = float(gates_cfg["worst_decile_threshold"])
    mother_p10 = mother_stats.get("p10")
    gates.append({
        "gate_id": "g3_worst_decile",
        "name": "最差 10% 分位收益优于 -6% 且相对母样本 -9.593% 收敛",
        "threshold": f"p10 > {threshold}",
        "value": (f"p10={p10:.6f}" if p10 is not None
                  else "no_executable_trades"),
        "passed": bool(p10 is not None and p10 > threshold),
        "evidence": (
            f"legacy_anchor={anchor} mother_p10="
            f"{mother_p10 if mother_p10 is not None else 'na'}"
        ),
    })

    unbuyable = int(
        (trades["one_word_limit_up_unbuyable"] == "True").sum()
    )
    gates.append({
        "gate_id": "g4_no_unbuyable_reliance",
        "name": "结果不依赖不可买的一字板",
        "threshold": "executable 不含一字涨停不可买行",
        "value": f"unbuyable_excluded={unbuyable}",
        "passed": bool(len(net_returns)),
        "evidence": (
            f"executable={len(net_returns)} "
            f"one_word_up_unbuyable={unbuyable}"
        ),
    })

    group_failures: list[str] = []
    group_total = sum(
        float(row.sum_net) for row in
        group_rows[group_rows["dim"] == "month"].itertuples(index=False)
    )
    for dim in ("month", "market_state", "circ_tercile"):
        dim_rows = group_rows[group_rows["dim"] == dim]
        if len(dim_rows) < 2:
            group_failures.append(f"{dim}:single_group")
            continue
        total = sum(float(row.sum_net) for row in dim_rows.itertuples(index=False))
        if total == 0:
            continue
        worst = max(
            abs(float(row.share_of_total))
            for row in dim_rows.itertuples(index=False)
            if row.share_of_total != ""
        )
        if worst > float(gates_cfg["group_share_threshold"]):
            group_failures.append(f"{dim}:share={worst:.3f}")
    gates.append({
        "gate_id": "g5_group_contribution",
        "name": "单月/市场状态/市值分组不出现收益完全由单一组贡献",
        "threshold": (f"每组 |share| <= {gates_cfg['group_share_threshold']} "
                      "且 >=2 组有成交"),
        "value": "pass" if not group_failures else ";".join(group_failures),
        "passed": not group_failures,
        "evidence": f"group_total_net={group_total:.6f}",
    })

    gates.append({
        "gate_id": "g6_actual_vs_theoretical",
        "name": "实际成交偏差单独报告",
        "threshold": "前向模拟阶段人工记录",
        "value": "na_historical_replay",
        "passed": True,
        "evidence": (
            "历史回放输出理论口径与假设披露（D+1 open 近似竞价价）；"
            "真实前向模拟阶段以人工记录 9:25 竞价与成交价为准"
        ),
    })
    return gates


def recompute_calmar(equity: pd.DataFrame) -> dict[str, Any]:
    values = pd.to_numeric(equity["account_equity"], errors="coerce").tolist()
    if not values:
        return {"available": False, "reason": "no_equity"}
    total_return = values[-1] / values[0] - 1.0 if values[0] else None
    max_drawdown = min(
        pd.to_numeric(equity["drawdown"], errors="coerce").tolist()
    )
    if total_return is None or max_drawdown == 0:
        return {
            "available": False,
            "reason": "zero_drawdown_or_no_return",
            "total_return": total_return,
            "max_drawdown": round(max_drawdown, 6),
        }
    return {
        "available": True,
        "total_return": round(total_return, 6),
        "max_drawdown": round(max_drawdown, 6),
        "calmar": round(total_return / abs(max_drawdown), 6),
    }


def recompute_survey_summary(pool: pd.DataFrame) -> pd.DataFrame:
    eligible = pool[pool["excluded"] == "False"]
    rows: list[dict[str, str]] = []
    for date in sorted(pool["trade_date"].unique()):
        day = pool[pool["trade_date"] == date]
        day_eligible = eligible[eligible["trade_date"] == date]
        rows.append({
            "summary_type": "day",
            "summary_key": date,
            "value": (f"eligible={int(len(day_eligible))};"
                      f"top2={int(day_eligible['is_top2'].eq('True').sum())};"
                      f"events={int(len(day))}"),
        })
    for month in sorted(pool["trade_date"].str[:6].unique()):
        month_eligible = eligible[eligible["trade_date"].str[:6] == month]
        rows.append({
            "summary_type": "month",
            "summary_key": month,
            "value": (f"eligible={int(len(month_eligible))};"
                      f"top2={int(month_eligible['is_top2'].eq('True').sum())}"),
        })
    for reason, count in (
        pool["exclude_reasons"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    ):
        rows.append({
            "summary_type": "reason", "summary_key": str(reason),
            "value": str(int(count)),
        })
    for feature, count in (
        pool["missing_reason"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    ):
        rows.append({
            "summary_type": "feature", "summary_key": str(feature),
            "value": (f"missing={int(count)};rate="
                      f"{count / len(pool) if len(pool) else 0:.6f}"),
        })
    return pd.DataFrame(rows)


def _frame_equals(expected: pd.DataFrame, actual: pd.DataFrame,
                  tolerance: float = 1e-9) -> int:
    """按列名与行序比较；None/空串互相视为相等，数值按容差，其余字符串精确。

    两侧均忽略 row_hash（哈希已单独逐行复算）。
    """
    expected = expected.drop(columns=["row_hash"], errors="ignore")
    actual = actual.drop(columns=["row_hash"], errors="ignore")
    if expected.columns.tolist() != actual.columns.tolist():
        return 1
    bad = 0
    for column in expected.columns:
        exp = expected[column].reset_index(drop=True)
        act = actual[column].reset_index(drop=True)
        if exp.dtype == object:
            exp = exp.replace("", None)
        if act.dtype == object:
            act = act.replace("", None)
        exp_num = pd.to_numeric(exp, errors="coerce")
        act_num = pd.to_numeric(act, errors="coerce")
        both_numeric = exp_num.notna() & act_num.notna()
        if both_numeric.any():
            bad += int(((exp_num[both_numeric] - act_num[both_numeric])
                        .abs() > tolerance).sum())
            bad += int((exp.isna() != act.isna()).sum())
        else:
            bad += int((exp.fillna("") != act.fillna("")).sum())
    return bad


# ---------------------------------------------------------------------------
# 主验收流程
# ---------------------------------------------------------------------------

def verify_manifest_hash(manifest_path: Path, manifest: dict[str, Any]) -> str:
    """返回 manifest 文件自身 SHA-256（构建器打印值即文件哈希，无自引用字段）。"""
    declared = manifest.get("manifest_sha256")
    if declared is not None:
        raise RuntimeError("walk_forward 清单不允许自引用 manifest_sha256 字段")
    return sha256(manifest_path)


def verify_run_dir(
    run_dir: Path, *, check_environment: bool = True,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError("验收目录必须是 reports/ 下的直接子目录")
    require_mode(run_dir, 0o700)
    manifest_path = run_dir / "manifest.json"
    require_mode(manifest_path, 0o600)
    manifest = read_json(manifest_path)
    if (
        manifest.get("mode") != EXPECTED_MODE
        or manifest.get("status") != "complete"
        or manifest.get("error") is not None
    ):
        raise RuntimeError("manifest 身份、状态或错误标记不合规")
    if str(manifest.get("transaction_read_only")) != "on":
        raise RuntimeError("manifest 未声明只读事务")
    if int(manifest.get("database_writes", -1)) != 0:
        raise RuntimeError("manifest 声明了数据库写入")

    contract = load_contract()
    binding = contract.get("frozen_binding") or {}
    inputs = manifest.get("inputs") or {}
    candidates_dir_value = inputs.get("candidates_dir")
    candidates_sha_declared = inputs.get("candidates_manifest_sha256")
    if not isinstance(candidates_dir_value, str) \
            or not isinstance(candidates_sha_declared, str):
        raise RuntimeError("manifest inputs 声明缺失")
    candidates_dir = (PROJECT_ROOT / candidates_dir_value).resolve()
    if candidates_dir.parent != reports_root or not candidates_dir.is_dir():
        raise RuntimeError("候选输入目录必须是 reports/ 下的直接子目录")
    if binding.get("candidates_manifest_sha256") != candidates_sha_declared:
        raise RuntimeError(
            "契约 frozen_binding 候选清单哈希与 manifest 不一致"
        )
    candidates_manifest = read_json(candidates_dir / "manifest.json")
    candidates_sha_actual = sha256(candidates_dir / "manifest.json")
    if candidates_sha_actual != candidates_sha_declared:
        raise RuntimeError("候选清单 SHA-256 与 manifest 声明不一致")

    if check_environment:
        git_commit, frozen_commit = verify_environment(manifest)
    else:
        git_commit = str(manifest.get("git_commit"))
        frozen_commit = str(manifest.get("frozen_commit"))
    if not re.fullmatch(r"[0-9a-f]{40}", git_commit) \
            or not re.fullmatch(r"[0-9a-f]{40}", frozen_commit):
        raise RuntimeError("清单提交标识格式不合规")
    if binding.get("candidate_builder_commit") != frozen_commit:
        raise RuntimeError("契约 frozen_binding 候选提交与 manifest 不一致")
    candidates_git_commit = candidates_manifest.get("git_commit")
    if candidates_git_commit != frozen_commit:
        raise RuntimeError(
            f"候选清单冻结提交 {candidates_git_commit} 与 manifest 不一致"
        )
    if str(candidates_manifest.get("start_date")) \
            != str(manifest.get("start_date")) \
            or str(candidates_manifest.get("end_date")) \
            != str(manifest.get("end_date")):
        raise RuntimeError("候选清单日期区间与 manifest 不一致")

    files = manifest.get("outputs")
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise RuntimeError("manifest 产物文件集合不完整")

    per_file: dict[str, tuple[int, int]] = {}
    frames: dict[str, pd.DataFrame] = {}
    for filename, (output_name, key_columns) in FILES.items():
        record = files[filename]
        path = run_dir / filename
        if not path.is_file():
            raise RuntimeError(f"产物文件缺失: {filename}")
        require_mode(path, 0o600)
        if sha256(path) != record.get("sha256"):
            raise RuntimeError(f"产物文件哈希不一致: {filename}")
        frame = read_csv_gz(path)
        if int(record.get("rows", -1)) != len(frame):
            raise RuntimeError(f"产物行数与 manifest 不一致: {filename}")
        unique = int(frame[key_columns].drop_duplicates().shape[0])
        if unique != int(record.get("unique_business_keys", -1)):
            raise RuntimeError(f"业务键唯一数与 manifest 不一致: {filename}")
        columns = contract["outputs"][output_name]["output_columns"]
        if frame.columns.tolist() != columns:
            raise RuntimeError(f"产物列与契约不一致: {filename}")
        hash_columns = [column for column in columns if column != "row_hash"]
        rebuilt = rebuild_row_hash(
            frame, hash_columns, BOOL_CSV_COLUMNS.get(filename, set())
        )
        if (rebuilt != frame["row_hash"]).any():
            raise RuntimeError(f"逐行哈希不一致: {filename}")
        per_file[filename] = (len(frame), unique)
        frames[filename] = frame

    pool = frames["pool_survey.csv.gz"]
    trades = frames["trades.csv.gz"]
    equity = frames["equity.csv.gz"]
    rw = frames["rolling_windows.csv.gz"]
    group_frame = frames["group_performance.csv.gz"]
    gates_frame = frames["gates.csv.gz"]
    survey_summary = frames["survey_summary.csv.gz"]

    scoring = candidates_manifest.get("scoring") or {}
    weights = (scoring.get("weights") or {})
    if not weights:
        raise RuntimeError("候选清单缺少评分权重")
    penalty = float(scoring.get("concept_missing_penalty", 0.0))
    if check_pool_survey(pool, weights, penalty):
        raise RuntimeError("pool_survey 业务不变量不合规")
    if check_trades(trades, contract):
        raise RuntimeError("trades 撮合/熔断不变量不合规")
    if check_equity(equity, contract):
        raise RuntimeError("equity 净值不变量不合规")

    calendar = sorted(pool["trade_date"].unique())
    audit_path = run_dir / "audit.json"
    require_mode(audit_path, 0o600)
    audit = read_json(audit_path)
    window_cfg = audit.get("window") or {}
    if int(window_cfg.get("n_trading_days", -1)) != len(calendar):
        raise RuntimeError("audit 交易日数与 pool_survey 不一致")
    if str(window_cfg.get("start_date")) != str(manifest.get("start_date")) \
            or str(window_cfg.get("end_date")) != str(manifest.get("end_date")):
        raise RuntimeError("audit 窗口边界与 manifest 不一致")
    if str(equity.iloc[0]["trade_date"]) != str(manifest.get("start_date")):
        raise RuntimeError("equity 起始日期与 manifest 不一致")
    if str(equity.iloc[-1]["trade_date"]) != str(window_cfg.get("d2_end_date")):
        raise RuntimeError("equity 末日期与 audit d2_end_date 不一致")
    if len(equity) < len(calendar):
        raise RuntimeError("equity 天数少于交易日内核")

    # ---- 滚动窗口 ----
    if len(rw):
        expected_rw = recompute_rolling_windows(pool, trades, calendar, contract)
        if (rw["window_id"].astype(int).tolist()
                != expected_rw["window_id"].tolist()):
            raise RuntimeError("滚动窗口 window_id 序列不一致")
        if _frame_equals(expected_rw, rw) != 0:
            raise RuntimeError("滚动窗口统计复算不一致")
    if int(audit.get("counts", {}).get("rolling_windows", -1)) != len(rw):
        raise RuntimeError("audit 滚动窗口数与 CSV 不一致")

    # ---- 分组绩效 ----
    candidates_files = candidates_manifest.get("files")
    if not isinstance(candidates_files, list):
        raise RuntimeError("候选清单缺少 files 记录")
    market_record = next(
        (record for record in candidates_files
         if record.get("file") == "market_summary.csv.gz"), None
    )
    if market_record is None \
            or sha256(candidates_dir / "market_summary.csv.gz") \
            != market_record.get("sha256"):
        raise RuntimeError("候选清单市场摘要哈希不一致")
    candidates_market = read_csv_gz(candidates_dir / "market_summary.csv.gz")
    expected_group = recompute_group_performance(
        pool, trades, candidates_market, calendar, contract
    )
    if _frame_equals(expected_group, group_frame) != 0:
        raise RuntimeError("分组绩效复算不一致")

    # ---- survey_summary ----
    expected_summary = recompute_survey_summary(pool)
    if _frame_equals(expected_summary, survey_summary) != 0:
        raise RuntimeError("survey_summary 复算不一致")

    # ---- 母样本 / calmar / 门禁 ----
    mother_stats = recompute_mother_stats(pool)
    benchmarks = audit.get("benchmarks") or {}
    if benchmarks.get("mother") != mother_stats:
        raise RuntimeError("audit 母样本统计与 CSV 不一致")
    calmar = recompute_calmar(equity)
    if benchmarks.get("calmar") != calmar:
        raise RuntimeError("audit Calmar 与 CSV 不一致")
    expected_gates = recompute_gates(
        trades, equity, expected_group, mother_stats, contract
    )
    if len(gates_frame) != len(expected_gates):
        raise RuntimeError("门禁行数与复算不一致")
    for expected, actual in zip(expected_gates, gates_frame.itertuples(index=False)):
        for key, value in expected.items():
            if str(actual._asdict().get(key)) != str(value):
                raise RuntimeError(f"门禁 {expected['gate_id']} 的 {key} 不一致")

    # ---- audit 计数与数据质量 ----
    counts = audit.get("counts") or {}
    expected_counts = {
        "event_rows": len(pool),
        "eligible": int((pool["excluded"] == "False").sum()),
        "top2": int((pool["is_top2"] == "True").sum()),
        "main_trades": len(trades),
        "executable_trades": int((trades["executable"] == "True").sum()),
        "one_word_up_unbuyable": int(
            (trades["one_word_limit_up_unbuyable"] == "True").sum()
        ),
        "no_d1_price": int((trades["no_d1_price"] == "True").sum()),
        "held_over": int((trades["held_over"] == "True").sum()),
        "lockout_skipped": int(
            (trades["circuit_breaker_skip"] == "True").sum()
        ),
        "mother_executable": mother_stats["n"],
        "rolling_windows": len(rw),
    }
    for key, value in expected_counts.items():
        if int(counts.get(key, -1)) != value:
            raise RuntimeError(f"audit counts.{key} 与 CSV 不一致")
    quality = audit.get("data_quality") or {}
    if int(quality.get("d1_price_missing", -1)) \
            != int((pool["has_d1_price"] == "False").sum()):
        raise RuntimeError("audit d1_price_missing 与 CSV 不一致")
    expected_rate = round(
        float((pool["has_d1_price"] == "False").mean()), 6
    )
    if float(quality.get("d1_price_missing_rate", -1)) != expected_rate:
        raise RuntimeError("audit d1_price_missing_rate 与 CSV 不一致")
    eligible = pool[pool["excluded"] == "False"]
    auction_missing = int(
        eligible["d1_gap_pct"].replace("", float("nan"))
        .isna().sum()
    )
    if int(quality.get("auction_gap_missing_eligible", -1)) != auction_missing:
        raise RuntimeError("audit auction_gap_missing_eligible 与 CSV 不一致")

    database = audit.get("database") or {}
    if str(database.get("transaction_read_only")) != "on" \
            or int(database.get("database_writes", -1)) != 0:
        raise RuntimeError("audit 未声明只读且零写入")
    assumptions = audit.get("assumptions") or {}
    execution = contract["execution"]
    if assumptions.get("cost_bps") != execution.get("cost_bps") \
            or assumptions.get("sleeves") != execution.get("sleeves") \
            or assumptions.get("buy_price_proxy") != "d1_open" \
            or assumptions.get("stop_anchor_proxy") != "d1_open":
        raise RuntimeError("audit assumptions 与契约不一致")
    gates_audit = audit.get("gates")
    if not isinstance(gates_audit, list) or len(gates_audit) != len(gates_frame):
        raise RuntimeError("audit 门禁列表与 CSV 不一致")

    # ---- manifest 勾稽 ----
    for filename, (rows, keys) in per_file.items():
        record = files[filename]
        if int(record["rows"]) != rows \
                or int(record["unique_business_keys"]) != keys:
            raise RuntimeError(f"manifest 输出记录与复算不一致: {filename}")
    if sha256(audit_path) != manifest.get("audit_sha256"):
        raise RuntimeError("manifest audit_sha256 与 audit.json 不一致")
    manifest_hash = verify_manifest_hash(manifest_path, manifest)

    return {
        "git_commit": git_commit,
        "frozen_commit": frozen_commit,
        "per_file": per_file,
        "eligible": expected_counts["eligible"],
        "top2": expected_counts["top2"],
        "main_trades": expected_counts["main_trades"],
        "executable": expected_counts["executable_trades"],
        "mother_executable": expected_counts["mother_executable"],
        "trade_dates": len(calendar),
        "manifest_sha256": manifest_hash,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 walk-forward v1.1 对比报告 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    print("walk_forward v1.1 dry-run 独立验收通过")
    current = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    print(
        f"  冻结提交={result['frozen_commit']} / 报告提交={result['git_commit']} "
        f"/ 当前提交={current}"
    )
    print(
        f"  eligible={result['eligible']} / top2={result['top2']} / "
        f"main_trades={result['main_trades']} / executable={result['executable']} "
        f"/ mother_executable={result['mother_executable']} "
        f"/ trade_dates={result['trade_dates']}"
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print(
        "  CSV 逐行哈希=全部通过 / 撮合与熔断=全部通过 / 滚动窗口与分组=全部通过 "
        "/ 门禁=全部通过 / 数据库写入=0"
    )


if __name__ == "__main__":
    main()
