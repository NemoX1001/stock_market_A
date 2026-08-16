"""独立验收 walk-forward S2-3 选择层升级 dry-run 落盘资产。

设计依据：docs/WALK_FORWARD_S2_3_DESIGN.md、scripts/s2_selection_precheck.py
与 schemas/walk_forward_s2_3.json。本脚本只读、无写库入口；从 gzip CSV 逐行复算
行哈希、业务键（层 × 线 × 交易日）、对冻结候选 CSV 独立重放 Q2 特征（add_selection_
features：按日合格行 turnover_rate 中位/分位）与 S2-3 判定线（main= L1 题材领涨+首封
早 / q2 / q2_top40）+ 过热过滤并与 pool_survey 逐行比对、T 日打板撮合不变量（T+1 开盘
卖无盘中止损 / t1_close_exit 收盘卖+止损保守成交 / 一字板不可买 / 熔断 / 市场状态空仓 /
sleeve 轮换 / 对称 adj）、净值不变量、母样本净收益、分组绩效、弹性门禁 e1-e6
（main/q2/q2_top40，L1 专属）与对照线（no_overheat/t1_close_exit）。工作树必须干净，
且报告提交（git_commit）下的构建脚本/计算模块/契约哈希与清单一致；候选构建器冻结件以
契约 frozen_binding 与候选清单哈希双重绑定。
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
from run_walk_forward_v3_dry_run import load_candidates
from runtime import PROJECT_ROOT
from walk_forward_s2_3 import add_selection_features, apply_selection


SCRIPT_PATH = Path(__file__).resolve()
BUILD_PATH = PROJECT_ROOT / "scripts" / "run_walk_forward_s2_3_dry_run.py"
MODULE_PATH = PROJECT_ROOT / "scripts" / "walk_forward_s2_3.py"
CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_s2_3.json"
EXPECTED_MODE = "walk_forward_s2_3_report"
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CHUNK_SIZE = 100_000

LAYERS = ("L1",)
LINES = ("main", "q2", "q2_top40", "no_overheat", "t1_close_exit")
GATE_LINES = ("main", "q2", "q2_top40")
VALID_LAYER_LINES = {
    (layer, line) for layer in LAYERS for line in LINES
}

FILES = {
    "pool_survey.csv.gz": (
        "pool_survey", ["layer", "trade_date", "ts_code"]
    ),
    "survey_summary.csv.gz": (
        "survey_summary", ["layer", "summary_type", "summary_key"]
    ),
    "group_performance.csv.gz": (
        "group_performance", ["layer", "dim", "group"]
    ),
    "trades.csv.gz": (
        "trades", ["layer", "line", "trade_date", "ts_code"]
    ),
    "equity.csv.gz": ("equity", ["layer", "line", "trade_date"]),
    "gates.csv.gz": ("gates", ["layer", "line", "gate_id"]),
    "hypothesis_lines.csv.gz": ("hypothesis_lines", ["layer", "line"]),
}

BOOL_CSV_COLUMNS = {
    "pool_survey.csv.gz": {
        "event_conflict", "source_gap", "excluded", "is_top2",
        "max_is_top3_u_member", "theme_diffusion_ge3", "q2", "q2_top40",
        "filter_overheat",
        "eligible_final", "market_state_skip", "no_up_limit",
        "one_word_limit_up_unbuyable", "no_t1_trading_day", "no_t1_price",
        "corporate_action_unresolved", "adj_symmetric_raw", "has_entry",
    },
    "trades.csv.gz": {
        "one_word_limit_up_unbuyable", "no_up_limit", "no_t1_trading_day",
        "no_t1_price", "corporate_action_unresolved", "market_state_skip",
        "circuit_breaker_skip", "held_over", "executable",
        "adj_symmetric_raw",
    },
    "equity.csv.gz": {"circuit_breaker_active"},
    "gates.csv.gz": {"passed"},
}

POOL_DECISION_FLAGS = [
    "no_up_limit", "one_word_limit_up_unbuyable", "no_t1_trading_day",
    "no_t1_price", "corporate_action_unresolved", "market_state_skip",
    "adj_symmetric_raw",
]

VALID_EXIT_REASONS = (
    "", "d1_close", "stop_loss", "d1_open",
    "d1_one_word_limit_down", "held_over_no_price",
)
EXIT_BY_LINE = {
    "main": {"d1_open", "d1_one_word_limit_down", "held_over_no_price"},
    "q2": {"d1_open", "d1_one_word_limit_down", "held_over_no_price"},
    "q2_top40": {"d1_open", "d1_one_word_limit_down",
                 "held_over_no_price"},
    "no_overheat": {"d1_open", "d1_one_word_limit_down",
                    "held_over_no_price"},
    "t1_close_exit": {"d1_close", "stop_loss", "d1_one_word_limit_down",
                      "held_over_no_price"},
}
VALID_LOCKOUT_REASONS = {
    "lockout_consecutive_stop_loss_3",
    "lockout_monthly_drawdown_12pct",
}
VALID_SKIPPED_REASONS = {"", "market_state_up", *VALID_LOCKOUT_REASONS}
VALID_EQUITY_BREAKER_REASONS = {
    "", "consecutive_stop_loss_3", "monthly_drawdown_12pct",
}
VALID_GROUPS = {
    "month": None, "market_state": {"up", "down", "range", "unknown"},
    "circ_tercile": {"tercile_1", "tercile_2", "tercile_3", "missing"},
}


def load_contract() -> dict[str, Any]:
    with CONTRACT_PATH.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward s2 契约版本不是 1")
    return contract


def _blob_sha(commit: str, relative: str) -> str:
    data = subprocess.run(
        ["git", "show", f"{commit}:{relative}"],
        cwd=PROJECT_ROOT, check=True, capture_output=True,
    ).stdout
    return hashlib.sha256(data).hexdigest()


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
        ("scripts/run_walk_forward_s2_3_dry_run.py",
         manifest.get("script_sha256"), "构建脚本"),
        ("scripts/walk_forward_s2_3.py",
         manifest.get("core_sha256"), "计算模块"),
        ("schemas/walk_forward_s2_3.json",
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


def read_csv_gz(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        gzip.open(path, "rt", encoding="utf-8"),
        dtype=str, keep_default_na=False,
    )


def _to_float(value: str) -> float | None:
    return None if value == "" else float(value)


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


def _elastic_recompute(net_values: list[float]) -> dict[str, Any]:
    if not net_values:
        return {"n": 0}
    values = [float(value) for value in net_values]
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value < 0]
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    pos_total = sum(wins)
    neg_total = abs(sum(losses))
    ordered = sorted(values)
    top = ordered[-max(1, round(len(ordered) * 0.1)):]
    tail_share = (sum(value for value in top if value > 0) / pos_total
                  if pos_total else None)
    return {
        "n": len(values),
        "win_rate": round(len(wins) / len(values), 6),
        "mean": round(sum(values) / len(values), 6),
        "median": _median_round(values),
        "sum": round(sum(values), 6),
        "profit_factor": (
            round(pos_total / neg_total, 6)
            if losses and neg_total > 0 else None
        ),
        "payoff_ratio": (
            round(avg_win / abs(avg_loss), 6)
            if losses and avg_loss else None
        ),
        "geometric_growth": round(
            math.prod(1.0 + value for value in values) - 1.0, 6
        ),
        "tail_share": round(tail_share, 6) if tail_share is not None else None,
        "max_single": round(max(values), 6),
    }


# ---------------------------------------------------------------------------
# 业务不变量
# ---------------------------------------------------------------------------

def check_pool_survey(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    bad = 0
    flags = BOOL_CSV_COLUMNS["pool_survey.csv.gz"]
    for column in flags:
        bad += int(frame[column].isin(["True", "False"]).eq(False).sum())
    bad += int(frame["layer"].isin(LAYERS).eq(False).sum())
    bad += int((frame["rank_in_day"] != "1").sum())
    bad += int((frame["is_top2"] != "True").sum())

    excluded = frame["excluded"].eq("True")
    overheat = frame["filter_overheat"].eq("True")
    eligible_final = frame["eligible_final"].eq("True")
    recomputed_final = (~excluded) & (~overheat)
    bad += int((recomputed_final != eligible_final).sum())

    skip_states = set(contract["execution"].get("market_state_skip") or [])
    mskip = frame["market_state_skip"].eq("True")
    bad += int((mskip & excluded).sum())
    bad += int((mskip & frame["market_state"].ne(
        "up" if "up" in skip_states else "skip")).sum())
    bad += int((excluded & frame["market_state"].ne("")).sum())
    bad += int((excluded & mskip).sum())
    non_skip_eligible = eligible_final & ~mskip
    bad += int((non_skip_eligible & frame["market_state"].isin(
        skip_states if skip_states else {"__none__"})).sum())

    no_up = frame["no_up_limit"].eq("True")
    one_word = frame["one_word_limit_up_unbuyable"].eq("True")
    no_t1_day = frame["no_t1_trading_day"].eq("True")
    no_t1_px = frame["no_t1_price"].eq("True")
    ca = frame["corporate_action_unresolved"].eq("True")
    mother_missing = frame["mother_net_return"].eq("")
    mother_expected_missing = excluded | no_up | no_t1_day | no_t1_px | ca
    bad += int((mother_missing != mother_expected_missing).sum())
    adj_sym = frame["adj_symmetric_raw"].eq("True")
    bad += int((adj_sym & mother_missing).sum())

    has_entry = frame["has_entry"].eq("True")
    recomputed_entry = (
        eligible_final & ~mskip & ~no_up & ~one_word
        & ~no_t1_day & ~no_t1_px & ~ca
    )
    bad += int((has_entry != recomputed_entry).sum())
    return bad


def recompute_selection_and_overheat(
    candidates_path: Path, contract: dict[str, Any],
    start_date: str, end_date: str,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """对冻结候选 CSV 重放：Q2 特征 + 过热日过滤 + S2-3 判定线（只写标志）。

    q2/q2_top40 由 add_selection_features 按日合格行分位复现（与构建器同一函数，
    保证口径一致）；sel_main/sel_q2/sel_q2_top40 按契约 selection_layers 判定。
    先重算 ll_first_time 中位交叉核对契约锚点（可复现、无需数据库）。
    """
    frame = load_candidates(candidates_path)
    frame = frame[
        (frame["trade_date"] >= start_date)
        & (frame["trade_date"] <= end_date)
    ].reset_index(drop=True)
    frame = add_selection_features(frame)
    frame = apply_selection(frame, contract)
    anchor = contract["selection_layers"]["medians_anchor"]
    eligible_rows = frame[~frame["excluded"]]
    recomputed_ft = float(pd.to_numeric(
        eligible_rows["ll_first_time"], errors="coerce").median())
    if abs(recomputed_ft - float(anchor["ll_first_time_median"])) > 1e-9:
        raise RuntimeError(
            "契约 ll_first_time 中位与冻结候选重算不一致: "
            f"{anchor['ll_first_time_median']} != {recomputed_ft}"
        )
    rule = contract["filters"]["s2_overheat"]
    mbh = pd.to_numeric(frame[rule["column"]], errors="coerce")
    eligible = ~frame["excluded"]
    overheat_days = set(
        frame.loc[eligible & mbh.ge(int(rule["threshold"])), "trade_date"]
    )
    overheat = eligible & frame["trade_date"].isin(overheat_days)
    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    pool_mask = (
        frame["layer"].eq("L1")
        & frame["theme_leader"].astype(str).eq("True")
    )
    for row in frame[pool_mask].itertuples(index=True):
        idx = row.Index
        key = (str(row.layer), str(row.trade_date), str(row.ts_code))
        result[key] = {
            "excluded": bool(frame["excluded"].loc[idx]),
            "filter_overheat": bool(overheat.loc[idx]),
            "eligible_final": (
                not bool(frame["excluded"].loc[idx])
                and not bool(overheat.loc[idx])
            ),
            "q2": bool(frame["q2"].loc[idx]),
            "q2_top40": bool(frame["q2_top40"].loc[idx]),
            "sel_main": bool(frame["sel_main"].loc[idx]),
            "sel_q2": bool(frame["sel_q2"].loc[idx]),
            "sel_q2_top40": bool(frame["sel_q2_top40"].loc[idx]),
        }
    return result


def check_pool_vs_candidates(
    pool: pd.DataFrame, candidates_path: Path, contract: dict[str, Any],
    start_date: str, end_date: str,
) -> int:
    """pool_survey 与冻结候选重放逐行比对（键集 + excluded + 过热 + Q2 特征）。"""
    expected = recompute_selection_and_overheat(
        candidates_path, contract, start_date, end_date
    )
    bad = 0
    if len(pool) != len(expected):
        return bad + abs(len(pool) - len(expected)) + 1
    for row in pool.itertuples(index=False):
        key = (str(row.layer), str(row.trade_date), str(row.ts_code))
        exp = expected.get(key)
        if exp is None:
            bad += 1
            continue
        bad += int((row.excluded == "True") != exp["excluded"])
        bad += int((row.filter_overheat == "True") != exp["filter_overheat"])
        bad += int((row.eligible_final == "True") != exp["eligible_final"])
        bad += int((row.q2 == "True") != exp["q2"])
        bad += int((row.q2_top40 == "True") != exp["q2_top40"])
    return bad


def check_trades(frame: pd.DataFrame, contract: dict[str, Any]) -> int:
    params = contract["execution"]
    cost = float(params["cost_bps"]) / 10000.0
    stop_pct = float(params["stop_loss_pct"])
    slip = float(params["stop_slippage"])
    bad = 0
    flags = BOOL_CSV_COLUMNS["trades.csv.gz"]
    disqualifying = [
        column for column in flags
        if column not in ("executable", "adj_symmetric_raw")
    ]
    for column in flags:
        bad += int(frame[column].isin(["True", "False"]).eq(False).sum())
    bad += int(frame["exit_reason"].isin(VALID_EXIT_REASONS).eq(False).sum())
    bad += int(frame["layer"].isin(LAYERS).eq(False).sum())
    bad += int(frame["line"].isin(LINES).eq(False).sum())
    combos = frame[["layer", "line"]].apply(tuple, axis=1)
    bad += int(combos.isin(VALID_LAYER_LINES).eq(False).sum())
    bad += int(frame["skipped_reason"].isin(
        VALID_SKIPPED_REASONS).eq(False).sum())
    entered = frame["sleeve"].ne("")
    for line in LINES:
        line_mask = frame["line"].eq(line)
        bad += int((entered & line_mask & frame["exit_reason"].isin(
            EXIT_BY_LINE[line]).eq(False)).sum())

    sleeve_values = frame["sleeve"].replace("", float("nan"))
    sleeve_num = pd.to_numeric(sleeve_values, errors="coerce")
    bad += int((sleeve_num.dropna().isin([0.0, 1.0]).eq(False)).sum())

    executable = frame["executable"].eq("True")
    held = frame["held_over"].eq("True")
    any_flag = frame[disqualifying].eq("True").any(axis=1)
    bad += int((executable & any_flag).sum())
    bad += int((~executable & ~any_flag).sum())
    bad += int((~executable & frame["exit_reason"].ne("") & ~held).sum())

    for column in ("entry_date", "d1_trade_date", "entry_price",
                   "stop_trigger_price", "adj_t", "adj_d1"):
        bad += int((entered & frame[column].eq("")).sum())
    bad += int((~entered & frame[["entry_price", "stop_trigger_price"]]
                .ne("").any(axis=1)).sum())
    bad += int((entered & frame["entry_date"].ne(frame["trade_date"])).sum())

    skip = frame["circuit_breaker_skip"].eq("True")
    bad += int((skip & frame["sleeve"].ne("")).sum())
    bad += int((skip & frame["skipped_reason"].eq("")).sum())
    bad += int((skip & frame["skipped_reason"].str.startswith(
        "lockout_").eq(False)).sum())

    unbuyable = frame["one_word_limit_up_unbuyable"].eq("True")
    bad += int((unbuyable & frame["sleeve"].ne("")).sum())

    mskip = frame["market_state_skip"].eq("True")
    bad += int((mskip & frame["executable"].eq("True")).sum())
    bad += int((mskip & frame["sleeve"].ne("")).sum())
    bad += int((mskip & frame["skipped_reason"].ne("market_state_up")).sum())
    bad += int((mskip & frame["exit_reason"].ne("")).sum())
    bad += int((mskip & frame["circuit_breaker_skip"].eq("True")).sum())
    for column in ("entry_date", "entry_price", "stop_trigger_price"):
        bad += int((mskip & frame[column].ne("")).sum())

    for flag in ("no_up_limit", "no_t1_trading_day", "no_t1_price",
                 "corporate_action_unresolved"):
        flagged = frame[flag].eq("True")
        bad += int((flagged & frame["sleeve"].ne("")).sum())
        bad += int((flagged & frame["exit_reason"].ne("")).sum())

    bad += int((held & ~frame["exit_reason"].isin(
        ("d1_one_word_limit_down", "held_over_no_price"))).sum())
    bad += int((held & executable).sum())
    bad += int((held & frame["exit_price"].ne("")).sum())

    entry_price = pd.to_numeric(frame["entry_price"], errors="coerce")
    trigger = pd.to_numeric(frame["stop_trigger_price"], errors="coerce")
    exit_price = pd.to_numeric(frame["exit_price"], errors="coerce")
    adj_t = pd.to_numeric(frame["adj_t"], errors="coerce")
    adj_d1 = pd.to_numeric(frame["adj_d1"], errors="coerce")
    gross = pd.to_numeric(frame["gross_return"], errors="coerce")
    net = pd.to_numeric(frame["net_return"], errors="coerce")
    expected_trigger = (entry_price * (1.0 - stop_pct)).round(6)
    bad += int((entered & (trigger != expected_trigger)).sum())

    stop = executable & frame["exit_reason"].eq("stop_loss")
    if stop.any():
        stop_exit = exit_price[stop]
        stop_trigger = trigger[stop]
        fill_cap = (stop_trigger * (1.0 - slip)).round(6)
        bad += int((stop_exit > fill_cap + 1e-6).sum())
        bad += int((frame.loc[stop, "exit_date"]
                    != frame.loc[stop, "d1_trade_date"]).sum())

    bad += int((executable & frame["line"].isin(
        ("main", "q2", "q2_top40", "no_overheat"))
        & frame["exit_reason"].ne("d1_open")).sum())
    bad += int((executable & frame["line"].eq("t1_close_exit")
                & frame["exit_reason"].isin(("d1_close", "stop_loss"))
                .eq(False)).sum())
    bad += int((executable & frame["exit_date"].ne(frame["d1_trade_date"])).sum())

    gross_cmp = (
        exit_price * adj_d1 / (entry_price * adj_t) - 1.0
    ).round(6)
    bad += int((executable & ((gross_cmp - gross).abs() > 1e-5)).sum())
    net_cmp = (gross - cost).round(6)
    bad += int((executable & (net_cmp != net)).sum())

    entered_frame = frame.loc[entered]
    for (_layer, _line), group in entered_frame.groupby(
            ["layer", "line"], sort=False):
        ordered = group.sort_values(
            ["trade_date", "ts_code"], kind="stable"
        )
        seq = pd.to_numeric(ordered["sleeve"], errors="coerce").tolist()
        bad += int(any(
            float(value) != float(index % 2)
            for index, value in enumerate(seq)
        ))
    return bad


def check_equity(frame: pd.DataFrame) -> int:
    bad = 0
    bad += int(frame["circuit_breaker_active"].isin(["True", "False"])
               .eq(False).sum())
    bad += int(frame["circuit_breaker_reason"].isin(
        VALID_EQUITY_BREAKER_REASONS).eq(False).sum())
    active = frame["circuit_breaker_active"].eq("True")
    bad += int((active != frame["circuit_breaker_reason"].ne("")).sum())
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
        bad += int(((dd_cmp - group_drawdown).abs() > 1e-4).sum())
        first = group.iloc[0]
        bad += int(first["account_equity"] != "1.0")
        bad += int(first["daily_return"] != "0.0")
        bad += int(first["circuit_breaker_active"] != "False")
        bad += int(first["n_open_positions"] != "0")
    return bad


def recompute_hypothesis_lines(
    trades: pd.DataFrame, equity: pd.DataFrame, contract: dict[str, Any],
) -> dict[tuple[str, str], dict[str, Any]]:
    min_executable = int(contract["gates"]["elastic"]
                         ["e5_min_executable_trades"]["threshold"])
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for layer in LAYERS:
        for line in LINES:
            layer_trades = trades[
                (trades["layer"] == layer) & (trades["line"] == line)
            ]
            layer_equity = equity[
                (equity["layer"] == layer) & (equity["line"] == line)
            ]
            executable = layer_trades[layer_trades["executable"] == "True"]
            net = pd.to_numeric(executable["net_return"].replace(
                "", float("nan")), errors="coerce").dropna().tolist()
            stats = _elastic_recompute(net)
            drawdowns = pd.to_numeric(layer_equity["drawdown"].replace(
                "", float("nan")), errors="coerce").dropna().tolist()
            max_dd = min(drawdowns) if drawdowns else None
            final_equity = (
                _to_float(layer_equity.iloc[-1]["account_equity"])
                if len(layer_equity) else None
            )
            n_days = len(layer_equity)
            annualized = None
            if final_equity is not None and final_equity > 0 and n_days > 0:
                annualized = round(
                    final_equity ** (252.0 / n_days) - 1.0, 6
                )
            if line == "main":
                note = "S2-3 判定基线 = M6 v2 判定线复现（L1 题材领涨+首封早，T+1 开盘卖，判弹性门禁 e1-e6）"
            elif line == "q2":
                note = "S3 选择层：+换手高（turnover_rate>=当日合格行中位，T+1 开盘卖，判弹性门禁 e1-e6）"
            elif line == "q2_top40":
                note = "S3 选择层：+换手前40%（当日合格行分位，T+1 开盘卖，判弹性门禁 e1-e6）"
            elif line == "no_overheat":
                note = "描述性对照线（同 main 开盘卖，无过热过滤，隔离过热效应，不判门禁）"
            else:
                note = "描述性对照线（原 S2 主口径：T+1 收盘卖+3% 盘中止损，不判门禁）"
            if line in GATE_LINES:
                if len(net) < min_executable:
                    note += "；成交不足 30 笔仅描述"
            out[(layer, line)] = {
                "n_candidate_days": int(layer_trades["trade_date"].nunique()),
                "n_trades": int(len(layer_trades)),
                "n_executable": len(net),
                "mean_net": stats.get("mean"),
                "median_net": stats.get("median"),
                "sum_net": stats.get("sum"),
                "win_rate": stats.get("win_rate"),
                "profit_factor": stats.get("profit_factor"),
                "payoff_ratio": stats.get("payoff_ratio"),
                "geometric_growth": stats.get("geometric_growth"),
                "annualized_geometric": annualized,
                "tail_share": stats.get("tail_share"),
                "max_single": stats.get("max_single"),
                "final_equity": final_equity,
                "max_drawdown": max_dd,
                "note": note,
            }
    return out


def check_hypothesis_lines(
    frame: pd.DataFrame, trades: pd.DataFrame, equity: pd.DataFrame,
    contract: dict[str, Any],
) -> int:
    expected = recompute_hypothesis_lines(trades, equity, contract)
    bad = 0
    if len(frame) != len(expected):
        return bad + abs(len(frame) - len(expected)) + 1
    numeric_fields = (
        "n_candidate_days", "n_trades", "n_executable", "mean_net",
        "median_net", "sum_net", "win_rate", "profit_factor", "payoff_ratio",
        "geometric_growth", "annualized_geometric", "tail_share",
        "max_single", "final_equity", "max_drawdown",
    )
    for row in frame.itertuples(index=False):
        exp = expected.get((str(row.layer), str(row.line)))
        if exp is None:
            bad += 1
            continue
        for field in numeric_fields:
            actual = _to_float(row._asdict().get(field, ""))
            expected_value = exp[field]
            bad += int(
                (actual is None) != (expected_value is None)
            )
            if actual is not None and expected_value is not None:
                bad += int(abs(actual - float(expected_value)) > 1e-5)
        bad += int(row.note != exp["note"])
    return bad


def check_gates(
    frame: pd.DataFrame, trades: pd.DataFrame, equity: pd.DataFrame,
    contract: dict[str, Any], n_trading_days: int,
) -> int:
    bad = 0
    gates_cfg = contract["gates"]["elastic"]
    for layer in LAYERS:
        for line in GATE_LINES:
            layer_trades = trades[
                (trades["layer"] == layer) & (trades["line"] == line)
            ]
            layer_equity = equity[
                (equity["layer"] == layer) & (equity["line"] == line)
            ]
            executable = layer_trades[layer_trades["executable"] == "True"]
            net = pd.to_numeric(executable["net_return"].replace(
                "", float("nan")), errors="coerce").dropna().tolist()
            stats = _elastic_recompute(net)
            drawdowns = pd.to_numeric(layer_equity["drawdown"].replace(
                "", float("nan")), errors="coerce").dropna().tolist()
            max_dd = min(drawdowns) if drawdowns else None
            dd_threshold = float(gates_cfg["e4_max_drawdown"]["threshold"])
            min_exec = int(gates_cfg["e5_min_executable_trades"]["threshold"])
            min_days = int(gates_cfg["e6_min_trading_days"]["threshold"])
            expected = {
                "e1_mean_positive": bool(
                    net and stats.get("mean") is not None and stats["mean"] > 0
                ),
                "e2_profit_factor": bool(
                    net and stats.get("profit_factor") is not None
                    and stats["profit_factor"] >= 1.0
                ),
                "e3_payoff_ratio": bool(
                    net and stats.get("payoff_ratio") is not None
                    and stats["payoff_ratio"] >= 1.0
                ),
                "e4_max_drawdown": bool(
                    max_dd is not None and max_dd >= -dd_threshold
                ),
                "e5_min_executable_trades": bool(len(net) >= min_exec),
                "e6_min_trading_days": bool(n_trading_days >= min_days),
            }
            line_gates = frame[
                (frame["layer"] == layer) & (frame["line"] == line)
            ]
            for row in line_gates.itertuples(index=False):
                expected_pass = expected.get(str(row.gate_id))
                if expected_pass is None:
                    bad += 1
                    continue
                bad += int((row.passed == "True") != expected_pass)
    return bad


def check_group_performance(frame: pd.DataFrame) -> int:
    bad = 0
    valid_dims = set(VALID_GROUPS)
    bad += int(frame["dim"].isin(valid_dims).eq(False).sum())
    for row in frame.itertuples(index=False):
        allowed = VALID_GROUPS.get(str(row.dim))
        if allowed is not None:
            bad += int(str(row.group) not in allowed)
        n_trades = pd.to_numeric(pd.Series([row.n_trades]),
                                 errors="coerce").iloc[0]
        bad += int(n_trades is None or n_trades < 0)
    for (_layer, dim), group in frame.groupby(["layer", "dim"], sort=False):
        sums = pd.to_numeric(group["sum_net"].replace(
            "", float("nan")), errors="coerce")
        total = sums.sum()
        if total and not math.isnan(total):
            shares = (sums / total).round(6)
            stored = pd.to_numeric(group["share_of_total"].replace(
                "", float("nan")), errors="coerce")
            bad += int((shares.fillna("") != stored.fillna(""))
                       .fillna(False).astype(bool).sum())
    return bad


def check_survey_summary(frame: pd.DataFrame,
                         pool: pd.DataFrame) -> int:
    bad = 0
    expected: list[dict[str, str]] = []
    for layer in LAYERS:
        layer_pool = pool[pool["layer"] == layer]
        for date in sorted(layer_pool["trade_date"].unique()):
            day = layer_pool[layer_pool["trade_date"] == date]
            expected.append({
                "layer": layer,
                "summary_type": "day",
                "summary_key": date,
                "value": (
                    f"leader={int(len(day))};"
                    f"eligible={int((day['excluded'] == 'False').sum())};"
                    f"overheat={int((day['filter_overheat'] == 'True').sum())};"
                    f"mother={int(day['mother_net_return'].ne('').sum())}"
                ),
            })
        for month in sorted(layer_pool["trade_date"].str[:6].unique()):
            month_pool = layer_pool[
                layer_pool["trade_date"].str[:6] == month
            ]
            mother_values = pd.to_numeric(
                month_pool["mother_net_return"].replace("", None),
                errors="coerce",
            ).dropna().tolist()
            expected.append({
                "layer": layer,
                "summary_type": "month",
                "summary_key": month,
                "value": (
                    f"leader={int(len(month_pool))};"
                    f"mother={len(mother_values)};"
                    f"mean={_mean_round(mother_values) if mother_values else 'na'};"
                    f"median={_median_round(mother_values) if mother_values else 'na'}"
                ),
            })
        for key in ("no_up_limit", "one_word_limit_up_unbuyable",
                    "no_t1_trading_day", "no_t1_price",
                    "corporate_action_unresolved", "market_state_skip",
                    "adj_symmetric_raw"):
            expected.append({
                "layer": layer,
                "summary_type": "skip",
                "summary_key": key,
                "value": str(int((layer_pool[key] == "True").sum())),
            })
    if len(frame) != len(expected):
        return bad + abs(len(frame) - len(expected)) + 1
    for row in frame.itertuples(index=False):
        target = {
            "layer": str(row.layer), "summary_type": str(row.summary_type),
            "summary_key": str(row.summary_key), "value": str(row.value),
        }
        bad += int(target not in expected)
    return bad


def check_trades_vs_pool(
    trades: pd.DataFrame, pool: pd.DataFrame, contract: dict[str, Any],
) -> int:
    """trades 与 pool_survey 决策标志逐行交叉核对。"""
    pool_index = {
        (str(row.layer), str(row.trade_date), str(row.ts_code)): row
        for row in pool.itertuples(index=False)
    }
    anchor = contract["selection_layers"]["medians_anchor"]
    bad = 0
    for row in trades.itertuples(index=False):
        key = (str(row.layer), str(row.trade_date), str(row.ts_code))
        pool_row = pool_index.get(key)
        if pool_row is None:
            bad += 1
            continue
        row_dict = row._asdict()
        preempted = row_dict.get("circuit_breaker_skip", "") == "True"
        mskip = row_dict.get("market_state_skip", "") == "True"
        if mskip and not preempted:
            bad += int(
                (row_dict.get("market_state_skip", "") == "True")
                != (pool_row._asdict().get("market_state_skip", "") == "True")
            )
        elif not preempted:
            for flag in POOL_DECISION_FLAGS:
                bad += int((row_dict.get(flag, "") == "True")
                           != (pool_row._asdict().get(flag, "") == "True"))
        # circuit_breaker_skip 优先（熔断先于价格/市场状态检查，v1.2 冻结顺序）；
        # market_state_skip 占位记录不评估价格类标志，只核对市场状态本身；
        # 占位/熔断记录不是真实入场，跳过判定线（sel_main/q2）条件核对
        if mskip or preempted:
            continue
        line = str(row.line)
        if line == "no_overheat":
            bad += int(pool_row.excluded != "False")
        elif line in ("main", "q2", "q2_top40", "t1_close_exit"):
            first_time = _to_float(getattr(pool_row, "ll_first_time", ""))
            sel_main = (
                pool_row.eligible_final == "True"
                and first_time is not None
                and first_time <= float(anchor["ll_first_time_median"])
            )
            bad += int(not sel_main)
            if line == "q2":
                bad += int(pool_row.q2 != "True")
            elif line == "q2_top40":
                bad += int(pool_row.q2_top40 != "True")
        else:
            bad += 1
    return bad


def verify_manifest_hash(manifest_path: Path,
                         manifest: dict[str, Any]) -> str:
    if "manifest_sha256" in manifest:
        raise RuntimeError("walk_forward s2_3 清单不允许自引用 manifest_sha256 字段")
    return sha256(manifest_path)


def verify_run_dir(run_dir: Path,
                   check_environment: bool = True) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError("验收目录必须是 reports/ 下的直接子目录")
    manifest_path = run_dir / "manifest.json"
    audit_path = run_dir / "audit.json"
    if not manifest_path.exists() or not audit_path.exists():
        raise RuntimeError("运行目录缺少 manifest.json 或 audit.json")
    with manifest_path.open(encoding="utf-8") as stream:
        manifest = json.load(stream)
    with audit_path.open(encoding="utf-8") as stream:
        audit = json.load(stream)
    if not isinstance(manifest, dict) or not isinstance(audit, dict):
        raise RuntimeError("manifest/audit 顶层必须是对象")
    if manifest.get("mode") != EXPECTED_MODE:
        raise RuntimeError(
            f"manifest mode 不是 {EXPECTED_MODE}: {manifest.get('mode')}"
        )
    if manifest.get("status") != "complete":
        raise RuntimeError(f"manifest 状态非 complete: {manifest.get('status')}")
    if manifest.get("git_dirty") is not False:
        raise RuntimeError("manifest git_dirty 标记不合规")
    if manifest.get("database_writes") != 0:
        raise RuntimeError("manifest 声明了数据库写入")
    if manifest.get("transaction_read_only") != "on":
        raise RuntimeError("manifest 未声明只读事务")

    if check_environment:
        git_commit, frozen_commit = verify_environment(manifest)
    else:
        git_commit = manifest.get("git_commit")
        frozen_commit = manifest.get("frozen_commit")
    contract = load_contract()
    binding = contract["frozen_binding"]
    if frozen_commit != binding["candidate_builder_commit"]:
        raise RuntimeError("契约 frozen_binding 候选提交与 manifest 不一致")

    candidates_dir_value = manifest.get("inputs", {}).get("candidates_dir")
    candidates_sha_declared = manifest.get("inputs", {}).get(
        "candidates_manifest_sha256"
    )
    if not candidates_dir_value or not candidates_sha_declared:
        raise RuntimeError("manifest inputs 声明缺失")
    candidates_dir = (PROJECT_ROOT / candidates_dir_value).resolve()
    if candidates_dir.parent != reports_root or not candidates_dir.is_dir():
        raise RuntimeError("候选输入目录必须是 reports/ 下的直接子目录")
    candidates_manifest_path = candidates_dir / "manifest.json"
    if not candidates_manifest_path.exists():
        raise RuntimeError("候选输入目录缺少 manifest.json")
    with candidates_manifest_path.open(encoding="utf-8") as stream:
        candidates_manifest = json.load(stream)
    if sha256(candidates_manifest_path) != candidates_sha_declared:
        raise RuntimeError("候选清单 SHA-256 与 manifest 声明不一致")
    if candidates_sha_declared != binding["candidates_manifest_sha256"]:
        raise RuntimeError("候选清单 SHA-256 与冻结契约不一致")
    candidate_commit = candidates_manifest.get("git_commit")
    if candidate_commit and candidate_commit != frozen_commit:
        raise RuntimeError("候选清单冻结提交与契约不一致")
    start_date = manifest.get("start_date")
    end_date = manifest.get("end_date")
    if not start_date or not end_date or start_date > end_date:
        raise RuntimeError("manifest 日期区间不合规")
    if str(candidates_manifest.get("start_date")) > start_date \
            or str(candidates_manifest.get("end_date")) < end_date:
        raise RuntimeError("候选清单日期区间与 manifest 不一致")
    if not re.fullmatch(r"[0-9]{8}", str(start_date)) \
            or not re.fullmatch(r"[0-9]{8}", str(end_date)):
        raise RuntimeError("manifest 日期格式不合规")

    expected_files = {filename for filename in FILES}
    declared_outputs = set(manifest.get("outputs", {}))
    if declared_outputs != expected_files:
        raise RuntimeError("manifest 产物文件集合不完整")
    for filename in expected_files:
        path = run_dir / filename
        if not path.exists():
            raise RuntimeError(f"产物文件缺失: {filename}")
        declared = manifest["outputs"][filename]
        if sha256(path) != declared["sha256"]:
            raise RuntimeError(f"产物文件哈希不一致: {filename}")
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode != 0o600:
            raise RuntimeError(f"产物文件权限不是 0600: {filename} ({mode:o})")

    contract_columns = contract["outputs"]
    frames: dict[str, pd.DataFrame] = {}
    for filename, (table, grain) in FILES.items():
        frame = read_csv_gz(run_dir / filename)
        columns = contract_columns[table]["output_columns"]
        if list(frame.columns) != columns:
            raise RuntimeError(f"产物列与契约不一致: {filename}")
        row_hash = rebuild_row_hash(
            frame, [column for column in columns if column != "row_hash"],
            BOOL_CSV_COLUMNS.get(filename, set()),
        )
        if (frame["row_hash"] != row_hash).any():
            raise RuntimeError(f"逐行哈希不一致: {filename}")
        unique = int(len(frame.drop_duplicates(grain)))
        declared = manifest["outputs"][filename]
        if len(frame) != declared["rows"]:
            raise RuntimeError(f"产物行数与 manifest 不一致: {filename}")
        if unique != declared["unique_business_keys"]:
            raise RuntimeError(f"业务键唯一数与 manifest 不一致: {filename}")
        frames[filename] = frame

    pool = frames["pool_survey.csv.gz"]
    trades = frames["trades.csv.gz"]
    equity = frames["equity.csv.gz"]
    gates = frames["gates.csv.gz"]
    hypothesis_lines = frames["hypothesis_lines.csv.gz"]
    survey_summary = frames["survey_summary.csv.gz"]
    group_performance = frames["group_performance.csv.gz"]

    bad = check_pool_survey(pool, contract)
    if bad:
        raise RuntimeError(f"pool_survey 业务不变量不合规 ({bad})")
    bad = check_trades(trades, contract)
    if bad:
        raise RuntimeError(f"trades 撮合/熔断不变量不合规 ({bad})")
    bad = check_equity(equity)
    if bad:
        raise RuntimeError(f"equity 净值不变量不合规 ({bad})")
    bad = check_trades_vs_pool(trades, pool, contract)
    if bad:
        raise RuntimeError(f"trades 与 pool_survey 决策标志交叉核对不合规 ({bad})")

    candidates_path = candidates_dir / "candidates.csv.gz"
    bad = check_pool_vs_candidates(
        pool, candidates_path, contract, start_date, end_date
    )
    if bad:
        raise RuntimeError("pool_survey Q2/过热/判定线与冻结候选重放不一致")
    bad = check_hypothesis_lines(
        hypothesis_lines, trades, equity, contract
    )
    if bad:
        raise RuntimeError("hypothesis_lines 统计与 trades/equity 重算不一致")
    window = audit.get("window", {})
    n_trading_days = window.get("n_trading_days")
    if not isinstance(n_trading_days, int):
        raise RuntimeError("audit 缺少 n_trading_days")
    bad = check_gates(gates, trades, equity, contract, n_trading_days)
    if bad:
        raise RuntimeError("gates 弹性门禁判定与 trades/equity 重算不一致")
    bad = check_group_performance(group_performance)
    if bad:
        raise RuntimeError("group_performance 分组不变量不合规")
    bad = check_survey_summary(survey_summary, pool)
    if bad:
        raise RuntimeError("survey_summary 与 pool_survey 重算不一致")

    sim_days = window.get("sim_days")
    d1_end_date = window.get("d1_end_date")
    if not isinstance(sim_days, int) or not d1_end_date:
        raise RuntimeError("audit 窗口边界缺失")
    for (layer, line), group in equity.groupby(
            ["layer", "line"], sort=False):
        dates = list(group.sort_values("trade_date")["trade_date"])
        if len(dates) != sim_days:
            raise RuntimeError("equity 交易日数与 audit 不一致")
        if dates[0] != start_date or dates[-1] != d1_end_date:
            raise RuntimeError("equity 窗口边界与 audit 不一致")

    if audit.get("mode") != EXPECTED_MODE:
        raise RuntimeError("audit mode 与清单不一致")
    if audit.get("current_commit") != git_commit:
        raise RuntimeError("audit current_commit 与 manifest 不一致")
    if audit.get("frozen_commit") != frozen_commit:
        raise RuntimeError("audit frozen_commit 与 manifest 不一致")
    if sha256(audit_path) != manifest.get("audit_sha256"):
        raise RuntimeError("audit.json SHA-256 与 manifest 不一致")
    if audit.get("counts", {}).get("pool_rows") != len(pool):
        raise RuntimeError("audit pool_rows 与 pool_survey 不一致")
    if audit.get("window", {}).get("n_trading_days") != n_trading_days:
        raise RuntimeError("audit 交易日数与 manifest 不一致")

    manifest_sha = verify_manifest_hash(manifest_path, manifest)
    return {
        "git_commit": git_commit,
        "frozen_commit": frozen_commit,
        "manifest_sha256": manifest_sha,
        "pool_rows": len(pool),
        "trades": len(trades),
        "equity": len(equity),
        "gates": len(gates),
        "hypothesis_lines": len(hypothesis_lines),
        "survey_summary": len(survey_summary),
        "group_performance": len(group_performance),
        "files": {
            filename: {
                "rows": int(manifest["outputs"][filename]["rows"]),
                "unique": int(
                    manifest["outputs"][filename]["unique_business_keys"]
                ),
            }
            for filename in FILES
        },
        "audit": audit,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", help="reports/ 下的 S2+选择层运行目录")
    args = parser.parse_args()
    result = verify_run_dir(Path(args.run_dir))
    audit = result["audit"]
    counts = audit["counts"]
    by_layer = counts["by_layer"]
    print("walk_forward s2_3 dry-run 独立验收通过")
    print(
        f"  冻结提交={result['frozen_commit']} / "
        f"当前提交={result['git_commit']}"
    )
    for layer in LAYERS:
        stats = by_layer[layer]
        print(
            f"  {layer}: eligible_v2={stats['eligible_v2']} "
            f"/ overheat={stats['overheat']} "
            f"/ eligible_final={stats['eligible_final']} "
            f"/ mother={stats['mother']} "
            f"/ main_trades={stats['main_trades']} "
            f"/ executable={stats['executable_main']} "
            f"/ q2={stats['q2_executable']} "
            f"/ q2_top40={stats['q2_top40_executable']}"
        )
    print(
        f"  trade_dates={audit['window']['n_trading_days']} / "
        f"pool={result['pool_rows']} / trades={result['trades']} / "
        f"equity={result['equity']} / gates={result['gates']}"
    )
    for filename, meta in result["files"].items():
        print(
            f"  {filename}: rows={meta['rows']} / "
            f"unique_keys={meta['unique']}"
        )
    print(
        f"  manifest_sha256={result['manifest_sha256']}"
    )
    print(
        "  CSV 逐行哈希=全部通过 / 撮合与熔断=全部通过 / "
        "选择层与过热重放=全部通过 / 门禁与对照线=全部通过 / "
        "数据库写入=0"
    )


if __name__ == "__main__":
    main()
