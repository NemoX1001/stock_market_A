"""独立验收 walk-forward v2 dry-run 落盘资产（v2 三层连板池分层回放）。

设计依据：docs/WALK_FORWARD_V2_DESIGN.md、docs/BOARD_LADDER_V2_DESIGN.md
与 schemas/walk_forward_v2.json。本脚本只读、无写库入口；从 gzip CSV 逐行复算
行哈希（复刻构建器 hash_series 的内存值格式化规则：数值 %.10g、bool→1/0、
缺失→""）、业务键（层 × 线 × 交易日）、D+1 回放撮合（止损触发/保守成交/
一字板/熔断/市场状态空仓/sleeve 轮换，按 layer×line 独立账户）、分层母样本
收益、滚动窗口稳定性、分组绩效、g1–g6 门禁（每层独立）与 H3/H4 描述性对照线，
不信任清单声明。工作树必须干净，且报告提交（git_commit）下的构建脚本/计算
模块/契约哈希与清单一致（以哈希绑定，而非 HEAD 相等），候选构建器冻结件以
契约 frozen_binding 与候选清单哈希双重绑定。v2 候选无评分：pool_survey 的
total_score 不入契约、trades 的 total_score 为占位列不参与判定；对照线只输出
不判门禁（M4 无 robust A 级正信号）。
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
BUILD_PATH = PROJECT_ROOT / "scripts" / "run_walk_forward_v2_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "walk_forward_v2.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v2.json"
EXPECTED_MODE = "walk_forward_v2_report"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CHUNK_SIZE = 100_000

LAYERS = ("L1", "L2", "L3")
LINES = ("baseline", "h3", "h4")
# 设计预登记（docs/WALK_FORWARD_V2_DESIGN.md §3）：h3 仅 L1、h4 仅 L2 描述线；
# baseline 为三层主账户，hypothesis 汇总行 layer 记 ""。
LINE_LAYER = {"baseline": "", "h3": "L1", "h4": "L2"}
VALID_LAYER_LINES = {
    ("L1", "baseline"), ("L2", "baseline"), ("L3", "baseline"),
    ("L1", "h3"), ("L2", "h4"),
}

FILES = {
    "pool_survey.csv.gz": (
        "pool_survey", ["layer", "trade_date", "ts_code"]
    ),
    "survey_summary.csv.gz": (
        "survey_summary", ["layer", "summary_type", "summary_key"]
    ),
    "rolling_windows.csv.gz": (
        "rolling_windows", ["layer", "window_id"]
    ),
    "group_performance.csv.gz": (
        "group_performance", ["layer", "dim", "group"]
    ),
    "trades.csv.gz": (
        "trades", ["layer", "line", "trade_date", "ts_code"]
    ),
    "equity.csv.gz": ("equity", ["layer", "line", "trade_date"]),
    "gates.csv.gz": ("gates", ["layer", "gate_id"]),
    "hypothesis_lines.csv.gz": ("hypothesis_lines", ["layer", "line"]),
}

BOOL_CSV_COLUMNS = {
    "pool_survey.csv.gz": {
        "event_conflict", "source_gap", "excluded", "is_top2",
        "max_is_top3_u_member", "theme_leader", "theme_diffusion_ge3",
        "has_d1_price", "d1_one_word_up", "d1_one_word_down",
        "corporate_action_unresolved",
    },
    "trades.csv.gz": {
        "one_word_limit_up_unbuyable", "one_word_limit_down_unsellable",
        "no_d1_price", "corporate_action_unresolved", "held_over",
        "executable", "circuit_breaker_skip", "market_state_skip",
        "h3_hit", "h4_hit",
    },
    "equity.csv.gz": {"circuit_breaker_active"},
    "gates.csv.gz": {"passed"},
}

# pool_survey 对照线标志为三态（仅 eligible 且 top2 行有 True/False，其余空串）。
TRI_STATE_COLUMNS = {"h3_eligible", "h4_eligible"}

# v2 候选池为事件层透传：limit_list_d 主源 + kpl_list_unconfirmed（kpl 独有
# 未确认事件，source_gap=True，冻结候选 99cc8b8 含 3488 行）
VALID_PRIMARY_SOURCES = ("limit_list_d", "kpl_list_unconfirmed")
VALID_EXIT_REASONS = (
    "", "stop_loss", "d2_close", "d2_one_word_limit_down",
    "held_over_no_price",
)
VALID_LOCKOUT_REASONS = (
    "lockout_consecutive_stop_loss_3", "lockout_monthly_drawdown_12pct",
    "market_state_up",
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
        raise RuntimeError("walk_forward v2 契约版本不是 1")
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
    for label, value in (
        ("git_commit", git_commit), ("frozen_commit", frozen_commit)
    ):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise RuntimeError(f"清单 {label} 格式不合规")
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{value}^{{commit}}"],
            cwd=PROJECT_ROOT, capture_output=True,
        )
        if exists.returncode != 0:
            raise RuntimeError(f"清单 {label} {value} 不存在于仓库")
    for relative, expected, label in (
        ("scripts/run_walk_forward_v2_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/walk_forward_v2.py",
         manifest.get("core_sha256"), "计算模块"),
        ("schemas/walk_forward_v2.json",
         manifest.get("contract_sha256"), "研究契约"),
    ):
        if _blob_sha(git_commit, relative) != expected:
            raise RuntimeError(f"报告提交中的{label}哈希与清单不一致")
        if sha256(PROJECT_ROOT / relative) != expected:
            raise RuntimeError(f"本地{label} SHA-256 与清单不一致")
    return git_commit, frozen_commit


def rebuild_row_hash(frame: pd.DataFrame, columns: list[str],
                     bool_columns: set[str]) -> pd.Series:
    """从 CSV 字符串帧重建构建器内存 fmt 文本并复算 row_hash。"""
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


def _pandas_quantile_round(series: pd.Series, quantile: float) -> float | None:
    """复刻 walk_forward_v2._quantile_of（pandas 线性插值分位，逐位一致）。"""
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return None
    return round(float(values.quantile(quantile)), 6)


def _safe_spearman(x: pd.Series, y: pd.Series) -> float | None:
    """Spearman 相关（秩相关，无 scipy 依赖）；样本 <3 或任一方差为 0 时返回 None。"""
    xx = pd.to_numeric(x.replace("", float("nan")), errors="coerce")
    yy = pd.to_numeric(y.replace("", float("nan")), errors="coerce")
    mask = xx.notna() & yy.notna()
    xx, yy = xx[mask], yy[mask]
    if len(xx) < 3 or xx.nunique() < 2 or yy.nunique() < 2:
        return None
    value = xx.rank().corr(yy.rank())
    return None if value is None or math.isnan(value) else round(value, 6)


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


# ---------------------------------------------------------------------------
# 业务不变量
# ---------------------------------------------------------------------------

def check_pool_survey(frame: pd.DataFrame) -> int:
    bad = 0
    for column in frame.columns:
        if column in BOOL_CSV_COLUMNS["pool_survey.csv.gz"]:
            bad += int(frame[column].isin(["True", "False"]).eq(False).sum())
    for column in TRI_STATE_COLUMNS:
        bad += int(frame[column].isin(["True", "False", ""]).eq(False).sum())
    bad += int(frame["layer"].isin(LAYERS).eq(False).sum())
    bad += int(frame["primary_source"].isin(VALID_PRIMARY_SOURCES)
               .eq(False).sum())

    excluded = frame["excluded"].eq("True")
    is_top2 = frame["is_top2"].eq("True")
    rank = frame["rank_in_day"]
    bad += int((excluded & is_top2).sum())
    bad += int((~excluded & rank.eq("")).sum())
    bad += int((excluded & rank.ne("")).sum())
    bad += int((excluded & frame["exclude_reasons"].eq("")).sum())
    bad += int((~excluded & frame["exclude_reasons"].ne("")).sum())
    ranks = pd.to_numeric(rank[~excluded], errors="coerce")
    bad += int((ranks < 1).sum())
    bad += int((is_top2 & ranks.ne(1) & ranks.ne(2)).sum())

    # 对照线标志仅对 eligible 且 top2 行有值（theme_missing_split 语义）
    tri = frame[list(TRI_STATE_COLUMNS)].ne("").any(axis=1)
    bad += int((tri & (excluded | ~is_top2)).sum())

    has_d1 = frame["has_d1_price"].eq("True")
    flags = frame[["d1_one_word_up", "d1_one_word_down",
                   "corporate_action_unresolved"]].eq("True").any(axis=1)
    bad += int((flags & ~has_d1).sum())
    # 母样本收益来自 v2 冻结 CSV（d1_gap_pct/d1_pct_chg 合成），与日线价格无关
    has_mother = frame["mother_net_return"].ne("")
    bad += int((has_mother & excluded).sum())
    return bad


def check_trades(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    params = contract["execution"]
    cost = float(params["cost_bps"]) / 10000.0
    stop_pct = float(params["stop_loss_pct"])
    slip = float(params["stop_slippage"])
    bad = 0
    flags = list(BOOL_CSV_COLUMNS["trades.csv.gz"])
    # h3_hit/h4_hit 是假设命中标记（可成交行也允许为 True），不算 disqualifying；
    # one_word_limit_down_unsellable 是 D+1 买入日一字跌停入口标记，按 V1_REPORT_DESIGN
    # §执行层（顺延至 D+2 收盘卖出 = 可成交）与 v1.4 先例，不算出口 disqualifying
    disqualifying = [
        column for column in flags
        if column not in ("executable", "h3_hit", "h4_hit",
                          "one_word_limit_down_unsellable")
    ]
    for column in flags:
        bad += int(frame[column].isin(["True", "False"]).eq(False).sum())
    bad += int(frame["exit_reason"].isin(VALID_EXIT_REASONS).eq(False).sum())
    # D+1 一字跌停入口：只允许 D+2 收盘卖出（可成交）或 D+2 顺延出口
    ld = frame["one_word_limit_down_unsellable"].eq("True")
    bad += int((ld & frame["exit_reason"].isin(
        ("d2_close", "d2_one_word_limit_down", "held_over_no_price")
    ).eq(False)).sum())
    bad += int((ld & frame["executable"].eq("True")
                & frame["exit_reason"].ne("d2_close")).sum())
    bad += int(frame["skipped_reason"].isin(
        ["", *VALID_LOCKOUT_REASONS]).eq(False).sum())
    bad += int(frame["layer"].isin(LAYERS).eq(False).sum())
    bad += int(frame["line"].isin(LINES).eq(False).sum())
    combos = frame[["layer", "line"]].apply(tuple, axis=1)
    bad += int(combos.isin(VALID_LAYER_LINES).eq(False).sum())
    # 对照线行：h3 线候选必须命中 h3 条件，h4 线必须命中 h4 条件
    bad += int((frame["line"].eq("h3") & frame["h3_hit"].eq("False")).sum())
    bad += int((frame["line"].eq("h4") & frame["h4_hit"].eq("False")).sum())

    sleeve_values = frame["sleeve"].replace("", float("nan"))
    sleeve_num = pd.to_numeric(sleeve_values, errors="coerce")
    bad += int((sleeve_num.dropna().isin([0.0, 1.0]).eq(False)).sum())

    executable = frame["executable"].eq("True")
    held = frame["held_over"].eq("True")
    any_flag = frame[disqualifying].eq("True").any(axis=1)
    bad += int((executable & any_flag).sum())
    bad += int((~executable & ~any_flag).sum())
    bad += int((executable & frame["skipped_reason"].ne("")).sum())
    bad += int((~executable & frame["exit_reason"].ne("") & ~held).sum())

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

    mskip = frame["market_state_skip"].eq("True")
    bad += int((mskip & frame["executable"].eq("True")).sum())
    bad += int((mskip & frame["sleeve"].ne("")).sum())
    bad += int((mskip & frame["skipped_reason"].ne("market_state_up")).sum())
    bad += int((mskip & frame["exit_reason"].ne("")).sum())
    bad += int((mskip & frame["circuit_breaker_skip"].eq("True")).sum())
    for column in ("d1_open", "d1_low", "entry_price", "stop_trigger_price"):
        bad += int((mskip & frame[column].ne("")).sum())

    bad += int((held & ~frame["exit_reason"].isin(
        ("d2_one_word_limit_down", "held_over_no_price"))).sum())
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

    # sleeve 轮换按独立账户（layer × line）分别校验
    entered_frame = frame.loc[entered]
    for (_layer, _line), group in entered_frame.groupby(
            ["layer", "line"], sort=False):
        ordered = group.sort_values(
            ["d1_trade_date", "ts_code"], kind="stable"
        )
        seq = pd.to_numeric(ordered["sleeve"], errors="coerce").tolist()
        bad += int(any(
            float(value) != float(index % 2)
            for index, value in enumerate(seq)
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
    bad += int(frame[["layer", "line"]].apply(tuple, axis=1)
               .isin(VALID_LAYER_LINES).eq(False).sum())

    s0 = pd.to_numeric(frame["sleeve0_value"], errors="coerce")
    s1 = pd.to_numeric(frame["sleeve1_value"], errors="coerce")
    account = pd.to_numeric(frame["account_equity"], errors="coerce")
    daily = pd.to_numeric(frame["daily_return"], errors="coerce")
    drawdown = pd.to_numeric(frame["drawdown"], errors="coerce")
    n_open = pd.to_numeric(frame["n_open_positions"], errors="coerce")
    bad += int((account.isna() | s0.isna() | s1.isna() | daily.isna()
                | drawdown.isna() | n_open.isna()).sum())
    bad += int((n_open < 0).sum())

    for (_layer, _line), group in frame.groupby(["layer", "line"], sort=False):
        group = group.sort_values("trade_date").reset_index(drop=True)
        group_s0 = pd.to_numeric(group["sleeve0_value"], errors="coerce")
        group_s1 = pd.to_numeric(group["sleeve1_value"], errors="coerce")
        group_account = pd.to_numeric(
            group["account_equity"], errors="coerce"
        )
        group_daily = pd.to_numeric(group["daily_return"], errors="coerce")
        group_drawdown = pd.to_numeric(group["drawdown"], errors="coerce")
        mean_cmp = (group_s0 + group_s1) / 2.0
        bad += int(((mean_cmp - group_account).abs() > 1e-5).sum())
        daily_cmp = group_account / group_account.shift(1) - 1.0
        daily_cmp.iloc[0] = 0.0
        bad += int(((daily_cmp - group_daily).abs() > 1e-5).sum())
        dd_cmp = group_account / group_account.cummax() - 1.0
        # 构建器 drawdown 用未舍入 equity 序列计算，验收器用 CSV 舍入值复算；
        # 允许 1e-5 量级舍入差异（沿用 v1.1/v1.4 验收器先例）。
        bad += int(((dd_cmp - group_drawdown).abs() > 1e-5).sum())
        first = group.iloc[0]
        bad += int(first["account_equity"] != "1.0")
        bad += int(first["daily_return"] != "0.0")
        bad += int(first["circuit_breaker_active"] != "False")
        bad += int(first["n_open_positions"] != "0")
    return bad


# ---------------------------------------------------------------------------
# 聚合重算（按层 / 按线）
# ---------------------------------------------------------------------------

def recompute_mother_stats(pool: pd.DataFrame, layer: str) -> dict[str, Any]:
    eligible = pool[(pool["excluded"] == "False") & (pool["layer"] == layer)]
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
    contract: dict[str, Any], layer: str,
) -> pd.DataFrame:
    length = int(contract["window"]["length_trading_days"])
    step = int(contract["window"]["step_trading_days"])
    eligible = pool[
        (pool["excluded"] == "False") & (pool["layer"] == layer)
    ].copy()
    eligible["mother_net_return"] = pd.to_numeric(
        eligible["mother_net_return"].replace("", float("nan")),
        errors="coerce",
    )
    layer_trades = trades[
        (trades["layer"] == layer) & (trades["line"] == "baseline")
    ]
    executable_by_date = set(
        layer_trades.loc[layer_trades["executable"] == "True", "trade_date"]
    )
    skipped_by_date = set(
        layer_trades.loc[layer_trades["market_state_skip"] == "True",
                         "trade_date"]
    )
    columns = [
        "layer", "window_id", "start_date", "end_date", "n_trading_days",
        "n_eligible", "n_top2", "n_mother_executable", "n_top1_executable",
        "n_market_state_skipped", "mother_mean_net", "mother_median_net",
        "top2_mean_net", "discrimination_gap", "corr_amount_yi",
    ]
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
        corr_amount = None
        if len(win) >= 3:
            corr_amount = _safe_spearman(
                win["amount_yi"], win["mother_net_return"]
            )
        rows.append({
            "layer": layer,
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[end - 1],
            "n_trading_days": length,
            "n_eligible": int(len(win)),
            "n_top2": int(len(top2_rows)),
            "n_mother_executable": len(mother_returns),
            "n_top1_executable": sum(
                1 for date in days if date in executable_by_date
            ),
            "n_market_state_skipped": sum(
                1 for date in days if date in skipped_by_date
            ),
            "mother_mean_net": mean_mother,
            "mother_median_net": _median_round(mother_returns),
            "top2_mean_net": mean_top2,
            "discrimination_gap": (
                round(mean_top2 - mean_mother, 6)
                if mean_top2 is not None and mean_mother is not None else None
            ),
            "corr_amount_yi": corr_amount,
        })
    return pd.DataFrame(rows, columns=columns)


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


def _cum20_map(pool: pd.DataFrame,
               calendar: list[str]) -> dict[str, float | None]:
    by_date: dict[str, float | None] = {}
    for date, group in pool.groupby("trade_date", sort=True):
        values = [value for value in group["sh_index_pct"] if value != ""]
        by_date[str(date)] = _to_float(values[0]) if values else None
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
    pool: pd.DataFrame, trades: pd.DataFrame, calendar: list[str],
    contract: dict[str, Any], layer: str,
) -> pd.DataFrame:
    eligible = pool[
        (pool["excluded"] == "False") & (pool["layer"] == layer)
    ].copy()
    eligible["circ_mv_yi"] = pd.to_numeric(
        eligible["circ_mv_yi"].replace("", float("nan")), errors="coerce"
    )
    circ_values = eligible["circ_mv_yi"].dropna().tolist()
    q33 = _quantile_round(pd.Series(circ_values, dtype="float64"), 0.333) \
        if circ_values else None
    q66 = _quantile_round(pd.Series(circ_values, dtype="float64"), 0.666) \
        if circ_values else None
    circ_by_key: dict[tuple[str, str], float | None] = {}
    for row in pool[pool["layer"] == layer].itertuples(index=False):
        circ_by_key[(row.trade_date, row.ts_code)] = _to_float(row.circ_mv_yi)

    def circ_group(value: float | None) -> str:
        if value is None or q33 is None or q66 is None:
            return "missing"
        if value <= q33:
            return "tercile_1"
        if value <= q66:
            return "tercile_2"
        return "tercile_3"

    cum20 = _cum20_map(pool, calendar)
    executable = trades[
        (trades["layer"] == layer)
        & (trades["line"] == "baseline")
        & (trades["executable"] == "True")
    ].copy()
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

    columns = [
        "layer", "dim", "group", "n_trades", "mean_net", "median_net",
        "sum_net", "share_of_total",
    ]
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
                "layer": layer,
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
    return pd.DataFrame(rows, columns=columns)


def recompute_gates(
    trades: pd.DataFrame, equity: pd.DataFrame, group_rows: pd.DataFrame,
    mother_stats: dict[str, Any], contract: dict[str, Any], layer: str,
) -> list[dict[str, Any]]:
    gates_cfg = contract["gates"]
    layer_exec = trades[
        (trades["layer"] == layer)
        & (trades["line"] == "baseline")
        & (trades["executable"] == "True")
    ]
    layer_equity = equity[
        (equity["layer"] == layer) & (equity["line"] == "baseline")
    ]
    net_returns = pd.to_numeric(layer_exec["net_return"],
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

    drawdowns = pd.to_numeric(layer_equity["drawdown"], errors="coerce")
    max_drawdown = min(drawdowns) if not drawdowns.isna().all() else None
    gates.append({
        "gate_id": "g2_max_drawdown",
        "name": "主账户双资金槽最大回撤不超过 15%",
        "threshold": f"drawdown >= -{gates_cfg['max_drawdown_pct']}",
        "value": (f"max_drawdown={max_drawdown:.6f}"
                  if max_drawdown is not None else "no_equity"),
        "passed": bool(
            max_drawdown is not None
            and max_drawdown >= -float(gates_cfg["max_drawdown_pct"])
        ),
        "evidence": f"equity_days={len(layer_equity)}",
    })

    ordered = sorted(net_returns)
    p10 = _pandas_quantile_round(pd.Series(ordered, dtype="float64"), 0.10) \
        if ordered else None
    threshold = float(gates_cfg["worst_decile_threshold"])
    mother_p10 = mother_stats.get("p10")
    gates.append({
        "gate_id": "g3_worst_decile",
        "name": "最差 10% 分位收益优于 -6% 且相对母样本收敛",
        "threshold": f"p10 > {threshold}",
        "value": (f"p10={p10:.6f}" if p10 is not None
                  else "no_executable_trades"),
        "passed": bool(p10 is not None and p10 > threshold),
        "evidence": (
            f"mother_p10={mother_p10 if mother_p10 is not None else 'na'}"
        ),
    })

    unbuyable = int(
        (trades[(trades["layer"] == layer)
                & (trades["line"] == "baseline")]
         ["one_word_limit_up_unbuyable"] == "True").sum()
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
    layer_groups = group_rows[group_rows["layer"] == layer]
    group_total = sum(
        float(row.sum_net) for row in
        layer_groups[layer_groups["dim"] == "month"].itertuples(index=False)
    )
    for dim in ("month", "market_state", "circ_tercile"):
        dim_rows = layer_groups[layer_groups["dim"] == dim]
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
    for layer in LAYERS:
        layer_pool = pool[pool["layer"] == layer]
        layer_eligible = eligible[eligible["layer"] == layer]
        for date in sorted(layer_pool["trade_date"].unique()):
            day = layer_pool[layer_pool["trade_date"] == date]
            day_eligible = layer_eligible[layer_eligible["trade_date"] == date]
            rows.append({
                "layer": layer,
                "summary_type": "day",
                "summary_key": date,
                "value": (f"eligible={int(len(day_eligible))};"
                          f"top2={int(day_eligible['is_top2'].eq('True').sum())};"
                          f"events={int(len(day))}"),
            })
        for month in sorted(layer_pool["trade_date"].str[:6].unique()):
            month_eligible = layer_eligible[
                layer_eligible["trade_date"].str[:6] == month
            ]
            rows.append({
                "layer": layer,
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
            "layer": "", "summary_type": "reason", "summary_key": str(reason),
            "value": str(int(count)),
        })
    for feature, count in (
        pool["missing_reason"].str.split(";").explode()
        .replace("", pd.NA).dropna().value_counts().items()
    ):
        rows.append({
            "layer": "", "summary_type": "feature", "summary_key": str(feature),
            "value": (f"missing={int(count)};rate="
                      f"{count / len(pool) if len(pool) else 0:.6f}"),
        })
    return pd.DataFrame(rows)


def recompute_hypothesis_lines(
    trades: pd.DataFrame, equity: pd.DataFrame, contract: dict[str, Any],
) -> pd.DataFrame:
    min_executable = int(contract["gates"]["min_executable_trades"])
    rows: list[dict[str, Any]] = []
    for line in LINES:
        line_trades = trades[trades["line"] == line]
        line_equity = equity[equity["line"] == line]
        layer = LINE_LAYER[line]
        executable = line_trades[line_trades["executable"] == "True"]
        net = pd.to_numeric(executable["net_return"],
                            errors="coerce").dropna().tolist()
        mean = sum(net) / len(net) if net else None
        drawdowns = pd.to_numeric(line_equity["drawdown"],
                                  errors="coerce").dropna().tolist()
        max_dd = min(drawdowns) if drawdowns else None
        final_equity = (
            pd.to_numeric(line_equity["account_equity"],
                          errors="coerce").dropna().tolist()[-1]
            if len(line_equity) else None
        )
        note = ""
        if line in ("h3", "h4"):
            note = (
                f"描述性对照线（M4 未过 robust A 级，不判门禁）；"
                f"min_executable={min_executable}"
            )
            if len(net) < min_executable:
                note += "；成交不足 30 笔仅描述"
        rows.append({
            "layer": layer,
            "line": line,
            "n_candidate_days": int(line_trades["trade_date"].nunique()),
            "n_trades": int(len(line_trades)),
            "n_executable": int(len(net)),
            "mean_net": round(mean, 6) if mean is not None else None,
            "median_net": _median_round(net),
            "sum_net": round(sum(net), 6) if net else None,
            "win_rate": (
                round(sum(1 for value in net if value > 0) / len(net), 6)
                if net else None
            ),
            "final_equity": final_equity,
            "max_drawdown": max_dd,
            "note": note,
        })
    return pd.DataFrame(rows)


def _frame_equals(expected: pd.DataFrame, actual: pd.DataFrame,
                  tolerance: float = 1e-9) -> int:
    """按列名与行序比较；None/空串互相视为相等，数值按容差，其余字符串精确。"""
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


def _dict_mismatch(expected: dict[str, Any], actual: dict[str, Any],
                   tolerance: float = 1e-9) -> int:
    """浅层 dict 数值/字符串比较（None 与缺失互等）。"""
    keys = set(expected) | set(actual)
    bad = 0
    for key in keys:
        exp, act = expected.get(key), actual.get(key)
        if exp is None or act is None:
            bad += int(exp is not act)
            continue
        if isinstance(exp, float) or isinstance(act, float):
            bad += int(abs(float(exp) - float(act)) > tolerance)
            continue
        bad += int(exp != act)
    return bad


# ---------------------------------------------------------------------------
# 主验收流程
# ---------------------------------------------------------------------------

def verify_manifest_hash(manifest_path: Path, manifest: dict[str, Any]) -> str:
    """返回 manifest 文件自身 SHA-256（构建器打印值即文件哈希，无自引用字段）。"""
    declared = manifest.get("manifest_sha256")
    if declared is not None:
        raise RuntimeError("walk_forward v2 清单不允许自引用 manifest_sha256 字段")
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
        bool_columns = BOOL_CSV_COLUMNS.get(filename, set()) \
            | TRI_STATE_COLUMNS
        rebuilt = rebuild_row_hash(frame, hash_columns, bool_columns)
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
    hypothesis_lines = frames["hypothesis_lines.csv.gz"]

    if check_pool_survey(pool):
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
    if len(equity) < len(calendar) * 5:
        raise RuntimeError("equity 天数少于 5 条账户线的交易日内核")

    # ---- 分层滚动窗口 / 分组绩效 / 母样本 ----
    mother_by_layer: dict[str, dict[str, Any]] = {}
    expected_rw_parts: list[pd.DataFrame] = []
    expected_group_parts: list[pd.DataFrame] = []
    for layer in LAYERS:
        mother_by_layer[layer] = recompute_mother_stats(pool, layer)
        expected_rw_parts.append(recompute_rolling_windows(
            pool, trades, calendar, contract, layer,
        ))
        expected_group_parts.append(recompute_group_performance(
            pool, trades, calendar, contract, layer,
        ))
    expected_rw = pd.concat(expected_rw_parts, ignore_index=True)
    if (rw[["layer", "window_id"]].astype({"window_id": int}).values.tolist()
            != expected_rw[["layer", "window_id"]].values.tolist()):
        raise RuntimeError("滚动窗口 layer/window_id 序列不一致")
    if _frame_equals(expected_rw, rw) != 0:
        raise RuntimeError("滚动窗口统计复算不一致")
    expected_group = pd.concat(expected_group_parts, ignore_index=True)
    if _frame_equals(expected_group, group_frame) != 0:
        raise RuntimeError("分组绩效复算不一致")

    # ---- survey_summary ----
    expected_summary = recompute_survey_summary(pool)
    if _frame_equals(expected_summary, survey_summary) != 0:
        raise RuntimeError("survey_summary 复算不一致")

    # ---- 分层门禁 ----
    expected_gate_rows: list[dict[str, Any]] = []
    for layer in LAYERS:
        expected_gate_rows.extend(recompute_gates(
            trades, equity, group_frame, mother_by_layer[layer],
            contract, layer,
        ))
    if len(gates_frame) != len(expected_gate_rows):
        raise RuntimeError("门禁行数与复算不一致")
    for expected, actual in zip(
            expected_gate_rows, gates_frame.itertuples(index=False)):
        for key, value in expected.items():
            if str(actual._asdict().get(key)) != str(value):
                raise RuntimeError(f"门禁 {expected['gate_id']} 的 {key} 不一致")
    if gates_frame["gate_id"].isna().any() \
            or len(gates_frame[["layer", "gate_id"]].drop_duplicates()) \
            != len(gates_frame):
        raise RuntimeError("门禁 g1–g6 复算不一致")

    # ---- 对照线描述统计 ----
    expected_hypothesis = recompute_hypothesis_lines(
        trades, equity, contract
    )
    if _frame_equals(expected_hypothesis, hypothesis_lines) != 0:
        raise RuntimeError("hypothesis_lines 复算不一致")

    # ---- audit 计数与数据质量 ----
    counts = audit.get("counts") or {}
    by_layer = counts.get("by_layer") or {}
    if int(counts.get("event_rows", -1)) != len(pool):
        raise RuntimeError("audit counts.event_rows 与 CSV 不一致")
    for layer in LAYERS:
        by = by_layer.get(layer)
        if not isinstance(by, dict):
            raise RuntimeError(f"audit counts.by_layer 缺少 {layer}")
        expected_counts = {
            "eligible": int(
                ((pool["layer"] == layer) & (pool["excluded"] == "False"))
                .sum()
            ),
            "top2": int(
                ((pool["layer"] == layer) & (pool["is_top2"] == "True"))
                .sum()
            ),
            "main_trades": int(
                ((trades["layer"] == layer) & (trades["line"] == "baseline"))
                .sum()
            ),
            "executable_trades": int(
                ((trades["layer"] == layer)
                 & (trades["line"] == "baseline")
                 & (trades["executable"] == "True")).sum()
            ),
            "one_word_up_unbuyable": int(
                ((trades["layer"] == layer)
                 & (trades["line"] == "baseline")
                 & (trades["one_word_limit_up_unbuyable"] == "True")).sum()
            ),
            "market_state_skip": int(
                ((trades["layer"] == layer)
                 & (trades["line"] == "baseline")
                 & (trades["market_state_skip"] == "True")).sum()
            ),
            "mother_executable": mother_by_layer[layer]["n"],
            "rolling_windows": int(
                len(expected_rw[expected_rw["layer"] == layer])
            ),
        }
        for key, value in expected_counts.items():
            if int(by.get(key, -1)) != value:
                raise RuntimeError(
                    f"audit counts.by_layer.{layer}.{key} 与 CSV 不一致"
                )
    lines = counts.get("lines") or {}
    expected_line_counts = {
        "baseline": {
            "layer": "all",
            "trades": int((trades["line"] == "baseline").sum()),
            "executable": int(
                ((trades["line"] == "baseline")
                 & (trades["executable"] == "True")).sum()
            ),
        },
        "h3": {
            "layer": "L1",
            "trades": int((trades["line"] == "h3").sum()),
            "executable": int(
                ((trades["line"] == "h3")
                 & (trades["executable"] == "True")).sum()
            ),
        },
        "h4": {
            "layer": "L2",
            "trades": int((trades["line"] == "h4").sum()),
            "executable": int(
                ((trades["line"] == "h4")
                 & (trades["executable"] == "True")).sum()
            ),
        },
    }
    for line, expected in expected_line_counts.items():
        actual_line = lines.get(line)
        if not isinstance(actual_line, dict):
            raise RuntimeError(f"audit counts.lines 缺少 {line}")
        if _dict_mismatch(expected, actual_line) != 0:
            raise RuntimeError(f"audit counts.lines.{line} 与 CSV 不一致")

    quality = audit.get("data_quality") or {}
    if int(quality.get("d1_price_missing", -1)) \
            != int((pool["has_d1_price"] == "False").sum()):
        raise RuntimeError("audit d1_price_missing 与 CSV 不一致")
    expected_rate = round(
        float((pool["has_d1_price"] == "False").mean()), 6
    )
    if float(quality.get("d1_price_missing_rate", -1)) != expected_rate:
        raise RuntimeError("audit d1_price_missing_rate 与 CSV 不一致")
    if int(quality.get("mother_return_available", -1)) \
            != int((pool["mother_net_return"] != "").sum()):
        raise RuntimeError("audit mother_return_available 与 CSV 不一致")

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
    if not isinstance(gates_audit, list) \
            or len(gates_audit) != len(gates_frame):
        raise RuntimeError("audit 门禁列表与 CSV 不一致")
    gate_frame_audit = pd.DataFrame(gates_audit)
    gate_columns = [c for c in contract["outputs"]["gates"]["output_columns"]
                    if c != "row_hash"]
    gate_frame_audit = gate_frame_audit[gate_columns]
    for expected, actual in zip(
            gate_frame_audit.itertuples(index=False),
            gates_frame.itertuples(index=False)):
        for column in gate_columns:
            if str(actual._asdict().get(column)) \
                    != str(expected._asdict().get(column)):
                raise RuntimeError(
                    f"audit 门禁 {actual.gate_id} 的 {column} 不一致"
                )
    hypothesis_audit = audit.get("hypothesis_lines")
    if not isinstance(hypothesis_audit, list) \
            or len(hypothesis_audit) != len(hypothesis_lines):
        raise RuntimeError("audit hypothesis_lines 列表与 CSV 不一致")
    hypothesis_columns = [
        c for c in contract["outputs"]["hypothesis_lines"]["output_columns"]
        if c != "row_hash"
    ]
    hypothesis_audit_df = pd.DataFrame(hypothesis_audit)[hypothesis_columns]
    if _frame_equals(hypothesis_audit_df,
                     hypothesis_lines.drop(columns=["row_hash"])) != 0:
        raise RuntimeError("audit hypothesis_lines 与 CSV 不一致")

    benchmarks = audit.get("benchmarks") or {}
    calmar_audit = benchmarks.get("calmar_by_layer") or {}
    for layer in LAYERS:
        expected_calmar = recompute_calmar(equity[
            (equity["layer"] == layer) & (equity["line"] == "baseline")
        ])
        actual_calmar = calmar_audit.get(layer)
        if not isinstance(actual_calmar, dict) \
                or _dict_mismatch(expected_calmar, actual_calmar) != 0:
            raise RuntimeError(f"audit calmar_by_layer.{layer} 与 CSV 不一致")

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
        "eligible": int((pool["excluded"] == "False").sum()),
        "top2": int((pool["is_top2"] == "True").sum()),
        "main_trades": int((trades["line"] == "baseline").sum()),
        "executable": int(
            ((trades["line"] == "baseline")
             & (trades["executable"] == "True")).sum()
        ),
        "by_layer": {
            layer: int(by_layer.get(layer, {}).get(
                "executable_trades", -1
            ))
            for layer in LAYERS
        },
        "trade_dates": len(calendar),
        "manifest_sha256": manifest_hash,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="独立复核 walk-forward v2 dry-run 落盘资产；只读且无写库入口"
    )
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = verify_run_dir(args.run_dir)
    print("walk_forward v2 dry-run 独立验收通过")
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
        f"/ trade_dates={result['trade_dates']}"
    )
    print(
        "  分层可成交: "
        + " / ".join(
            f"{layer}={result['by_layer'][layer]}"
            for layer in LAYERS
        )
    )
    for filename, (rows, keys) in result["per_file"].items():
        print(f"  {filename}: rows={rows} / unique_keys={keys}")
    print(f"  manifest_sha256={result['manifest_sha256']}")
    print(
        "  CSV 逐行哈希=全部通过 / 撮合与熔断=全部通过 / 分层滚动窗口与分组="
        "全部通过 / 门禁与对照线=全部通过 / 数据库写入=0"
    )


if __name__ == "__main__":
    main()
