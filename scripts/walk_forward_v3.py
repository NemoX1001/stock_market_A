"""离线可测的 walk-forward v3 计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_V3_DESIGN.md（S-D2 预算内最后一轮前提扩展，V3-A/V3-B
已拍板 A）与 schemas/walk_forward_v3.json。候选基线为 v2 三层连板池冻结件
（99cc8b8，manifest 430742fc...b5279）；v3 主口径 = v2 池 + v1.4 已验证过滤
（过热日 max_board_height>=7 全天空仓 + 分散 broad_u_concept_count>=3 行级剔除，
缺失不填充）+ 过滤后合格池按 amount_yi 降序 + ts_code 升序中性截断取每日每层
top1 + v1.2 冻结执行（市场状态空仓、止损/熔断/双槽/成本、d1_open 代理、D+2 收盘
卖）。预登记对照线：m5_baseline（v2 池无过滤，数字已验收于 walk_forward_v2，不
重跑，仅引用）+ d2_open_exit（执行仅出口改 D+2 开盘，T+1 合规，只描述不判门禁）。
共享 v1/v1.2/v2 模块撮合/熔断/门禁/基准函数，只读引用，不修改冻结件；D+2 开盘
出口在模块内独立实现主循环（复用 one_word_limit_down/_trade_record/next_n_days/
has_prices/_adj_factor 等共享函数）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward import (
    _adj_factor,
    _mean_of,
    _median_of,
    _trade_record,
    as_float,
    has_prices,
    market_state,
    next_n_days,
    one_word_limit_down,
    one_word_limit_up,
    unresolved_corporate_action,
)
from walk_forward_v1_2 import simulate_main_account
from walk_forward_v2 import compute_gates_v2, _safe_spearman


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v3.json"

LAYERS = ("L1", "L2", "L3")

# 预登记对照线（先于执行写入契约与设计，不在结果中事后挑线）：
# line -> 判定口径。main 判 g1–g6；m5_baseline/d2_open_exit 只输出不判门禁。
GATE_LINES = ("main",)
DESCRIPTIVE_LINES = ("m5_baseline", "d2_open_exit")
ALL_LINES = GATE_LINES + DESCRIPTIVE_LINES


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward v3 契约版本不是 1")
    return contract


def to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _join_reasons(existing: str, new_reasons: list[str]) -> str:
    parts = [part for part in [existing] + new_reasons if part]
    return ";".join(parts)


def apply_v1_4_filters(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> tuple[pd.DataFrame, dict[str, int]]:
    """v1.4 过滤：过热日空仓 + 分散行级剔除（只作用于 v2 合格行，缺失不填充）。

    过热按日级判定：当日市场最高板 max_board_height>=7 的交易日，该层全部合格行
    视为过滤（filter_overheat=True、excluded=True）。分散按行级判定：
    broad_u_concept_count>=3 且非缺失。返回 (带过滤标志的帧, 计数)。
    """
    out = frame.copy()
    out["filter_overheat"] = False
    out["filter_dispersion"] = False
    out["filtered"] = False
    eligible = out["excluded"] == False  # noqa: E712
    rules = contract["filters"]["v1_4"]
    overheat_rule = rules["overheat"]
    dispersion_rule = rules["dispersion"]

    mbh = to_numeric(out[overheat_rule["column"]])
    overheat_days = set(
        out.loc[eligible & (mbh >= int(overheat_rule["threshold"])),
                "trade_date"]
    )
    overheat = eligible & out["trade_date"].isin(overheat_days)

    buc = to_numeric(out[dispersion_rule["column"]])
    dispersion = eligible & buc.notna() & (
        buc >= int(dispersion_rule["threshold"])
    )

    out.loc[overheat, "filter_overheat"] = True
    out.loc[dispersion, "filter_dispersion"] = True
    newly = overheat | dispersion
    out.loc[newly, "filtered"] = True
    for idx in out.index[newly]:
        parts: list[str] = []
        if overheat.loc[idx]:
            parts.append(overheat_rule["reason"])
        if dispersion.loc[idx]:
            parts.append(dispersion_rule["reason"])
        out.loc[idx, "excluded"] = True
        out.loc[idx, "exclude_reasons"] = _join_reasons(
            str(out.loc[idx, "exclude_reasons"]), parts
        )
    counts = {
        "pool_rows": int(len(frame)),
        "eligible_v2": int(eligible.sum()),
        "filter_overheat_rows": int(overheat.sum()),
        "filter_dispersion_rows": int(dispersion.sum()),
        "filtered_rows": int(newly.sum()),
        "overheat_days": len(overheat_days),
        "eligible_final": int((~out["excluded"]).sum()),
    }
    return out, counts


def neutral_rank_and_cut(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """过滤后合格池按层内中性确定性规则截断（非信号，见契约 selection.note）。

    口径与 v1.4 一致：每层每日 amount_yi 降序 + ts_code 升序，rank_in_day=1..k、
    is_top2 = rank<=2。主口径执行层取每日每层 rank==1（amount_yi top1）。
    """
    out = frame.copy()
    out["rank_in_day"] = float("nan")
    out["is_top2"] = False
    eligible = ~out["excluded"]
    if eligible.any():
        ranked = out.loc[eligible].copy()
        ranked["_amount"] = to_numeric(ranked["amount_yi"])
        ranked = ranked.sort_values(
            ["_amount", "ts_code"],
            ascending=[False, True],
            kind="mergesort", na_position="last",
        )
        ranked["rank_in_day"] = (
            ranked.groupby(["layer", "trade_date"]).cumcount() + 1
        )
        ranked["is_top2"] = ranked["rank_in_day"] <= 2
        out.loc[eligible, "rank_in_day"] = ranked["rank_in_day"]
        out.loc[eligible, "is_top2"] = ranked["is_top2"]
    return out


def v3_mother_map(
    eligible: pd.DataFrame, contract: Mapping[str, Any]
) -> dict[tuple[str, str], dict[str, Any]]:
    """母样本净收益：D+1 竞价买入（d1_gap_pct 高开）→ D+1 收盘卖出（d1_pct_chg），
    扣 20bp（与 v2/theme_joint_diagnosis v1 同口径，纯 CSV 复现）。
    """
    cost = float(contract["execution"]["cost_bps"]) / 10000.0
    gap = to_numeric(eligible["d1_gap_pct"])
    chg = to_numeric(eligible["d1_pct_chg"])
    ok = gap.notna() & chg.notna()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in eligible[ok].itertuples(index=True):
        value = (1.0 + float(chg[row.Index]) / 100.0) / (
            1.0 + float(gap[row.Index]) / 100.0
        ) - 1.0 - cost
        out[(row.trade_date, row.ts_code)] = {
            "mother_net_return": round(value, 6),
        }
    return out


def line_candidates(
    eligible_final: pd.DataFrame, line: str, layer: str
) -> pd.DataFrame:
    """线候选：过滤后合格池每层每日 amount_yi top1（rank==1）。

    main 与 d2_open_exit 共用同一候选（差异只在执行出口）。
    """
    frame = eligible_final[
        (eligible_final["layer"] == layer)
        & (eligible_final["is_top2"])
        & (eligible_final["rank_in_day"] == 1)
    ].copy()
    return frame.reset_index(drop=True)


def simulate_line_v3(
    eligible_final: pd.DataFrame,
    line: str,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    sh_cum20: Mapping[str, float | None],
    layer: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """单层单线主账户回放：候选 = 过滤后层内每日 top1。

    main → v1.2 冻结引擎（D+2 收盘卖）；d2_open_exit → 模块内独立 D+2 开盘出口
    引擎。行内注入 layer/line 标记列。
    """
    line_cands = line_candidates(eligible_final, line, layer)
    if line_cands.empty:
        return [], []
    if line == "d2_open_exit":
        trades, equity = simulate_d2_open_exit_account(
            line_cands, day_map, calendar, contract, sh_cum20=sh_cum20,
        )
    else:
        trades, equity = simulate_main_account(
            line_cands, day_map, calendar, contract, sh_cum20=sh_cum20,
        )
    for trade in trades:
        trade["layer"] = layer
        trade["line"] = line
    for row in equity:
        row["layer"] = layer
        row["line"] = line
    return trades, equity


# ---------------------------------------------------------------------------
# D+2 开盘出口引擎（T+1 合规，V3-B 描述性对照线）
# ---------------------------------------------------------------------------

def _simulate_d2_open_exit_v1(
    candidates: pd.DataFrame,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """主账户 Top1 双槽回放，唯一差异：D+2 到期以开盘价卖出（v1 为收盘价）。

    与 v1 冻结引擎同构：D+1 open 近似竞价买入（d1_open 代理）、D+1 盘中止损
    （触发价锚 = d1_open*(1-3%)，成交价取 min(触发价*(1-滑点), low) 保守口径）、
    止损/熔断/双槽/成本 20bp 不变；D+2 一字跌停/无价顺延语义沿用 v1 冻结
    （held_over_no_price / d2_one_word_limit_down，executable=False）。
    """
    candidates = candidates[
        (~candidates["excluded"]) & candidates["is_top2"]
        & (candidates["rank_in_day"] == 1)
    ].reset_index(drop=True)
    params = contract["execution"]
    sleeves = int(params["sleeves"])
    cost = float(params["cost_bps"]) / 10000.0
    stop_pct = float(params["stop_loss_pct"])
    slip = float(params["stop_slippage"])
    tolerance = float(params["one_word_tolerance"])
    continuity = float(params["corporate_action_continuity_tolerance"])
    breaker_n = int(params["consecutive_stop_breaker"])
    breaker_days = int(params["breaker_trading_days"])
    dd_breaker = float(params["drawdown_breaker_pct"])
    dd_lookback = int(params["drawdown_lookback_days"])

    date_index = {date: index for index, date in enumerate(calendar)}
    cand_rows: list[dict[str, Any]] = []
    for row in candidates.itertuples(index=False):
        d1_date = next_n_days(calendar, date_index, row.trade_date, 1)
        d2_date = next_n_days(calendar, date_index, row.trade_date, 2)
        cand_rows.append({
            "trade_date": row.trade_date,
            "ts_code": row.ts_code,
            "name": row.name,
            "rank_in_day": row.rank_in_day,
            "total_score": row.total_score,
            "circ_mv_yi": row.circ_mv_yi,
            "d1_trade_date": d1_date,
            "d2_date": d2_date,
        })
    by_d1: dict[str, list[dict[str, Any]]] = {}
    trades: list[dict[str, Any]] = []
    for cand in cand_rows:
        if cand["d1_trade_date"] is None:
            record = _trade_record(cand, contract)
            record["no_d1_price"] = True
            trades.append(record)
            continue
        by_d1.setdefault(cand["d1_trade_date"], []).append(cand)

    sleeve_cash = [1.0] * sleeves
    open_positions: list[dict[str, Any]] = []
    equity_series: list[float] = []
    equity_rows: list[dict[str, Any]] = []
    consecutive_stops = 0
    lockout_until_index = -1
    lockout_reason = ""
    trade_ordinal = 0

    for index, day in enumerate(calendar):
        # 1) D+2 到期的持仓以开盘价卖出（D+1 盘中止损在买入当日已处理）
        remaining: list[dict[str, Any]] = []
        for pos in open_positions:
            if pos["sell_date"] != day:
                remaining.append(pos)
                continue
            d2 = day_map.get((day, pos["ts_code"]))
            if d2 is None or not has_prices(d2):
                pos["held_over"] = True
                pos["exit_reason"] = "held_over_no_price"
                pos["executable"] = False
                trades.append(pos)
                continue
            if one_word_limit_down(d2, tolerance):
                pos["held_over"] = True
                pos["exit_reason"] = "d2_one_word_limit_down"
                pos["executable"] = False
                trades.append(pos)
                continue
            exit_price = as_float(d2["open"]) * _adj_factor(d2)
            gross = exit_price / pos["entry_adj"] - 1.0
            net = gross - cost
            sleeve_cash[pos["sleeve"]] *= 1.0 + net
            pos["exit_date"] = day
            pos["exit_price"] = as_float(d2["open"])
            pos["exit_reason"] = "d2_open"
            pos["gross_return"] = round(gross, 6)
            pos["net_return"] = round(net, 6)
            pos["executable"] = True
            trades.append(pos)
            consecutive_stops = 0
        open_positions = remaining

        # 2) 当日 D+1 买入（同 v1 冻结引擎）
        for cand in sorted(by_d1.get(day, []), key=lambda c: c["ts_code"]):
            record = _trade_record(cand, contract)
            if index <= lockout_until_index:
                record["circuit_breaker_skip"] = True
                record["skipped_reason"] = f"lockout_{lockout_reason}"
                trades.append(record)
                continue
            d1 = day_map.get((day, cand["ts_code"]))
            if d1 is None or not has_prices(d1):
                record["no_d1_price"] = True
                trades.append(record)
                continue
            d2 = day_map.get((cand["d2_date"], cand["ts_code"])) \
                if cand["d2_date"] else None
            if one_word_limit_up(d1, tolerance):
                record["one_word_limit_up_unbuyable"] = True
                trades.append(record)
                continue
            if unresolved_corporate_action(d1, d2, continuity):
                record["corporate_action_unresolved"] = True
                trades.append(record)
                continue
            sleeve = trade_ordinal % sleeves
            trade_ordinal += 1
            record["sleeve"] = sleeve
            record["d1_open"] = as_float(d1["open"])
            record["d1_low"] = as_float(d1["low"])
            entry_adj = as_float(d1["open"]) * _adj_factor(d1)
            record["entry_price"] = as_float(d1["open"])
            trigger = as_float(d1["open"]) * (1.0 - stop_pct)
            record["stop_trigger_price"] = round(trigger, 6)
            if one_word_limit_down(d1, tolerance):
                record["one_word_limit_down_unsellable"] = True
                open_positions.append({
                    "trade_date": cand["trade_date"],
                    "ts_code": cand["ts_code"],
                    "name": cand["name"],
                    "rank_in_day": cand["rank_in_day"],
                    "total_score": cand["total_score"],
                    "circ_mv_yi": cand["circ_mv_yi"],
                    "sleeve": sleeve,
                    "d1_trade_date": day,
                    "d1_open": record["d1_open"],
                    "d1_low": record["d1_low"],
                    "entry_price": record["entry_price"],
                    "stop_trigger_price": record["stop_trigger_price"],
                    "exit_date": None,
                    "exit_price": None,
                    "exit_reason": None,
                    "gross_return": None,
                    "net_return": None,
                    "one_word_limit_up_unbuyable": False,
                    "one_word_limit_down_unsellable": True,
                    "no_d1_price": False,
                    "corporate_action_unresolved": False,
                    "held_over": False,
                    "executable": False,
                    "circuit_breaker_skip": False,
                    "skipped_reason": "",
                    "sell_date": cand["d2_date"],
                    "entry_adj": entry_adj,
                })
                continue
            low = as_float(d1["low"])
            if low is not None and low <= trigger:
                fill = min(trigger * (1.0 - slip), low)
                gross = fill * _adj_factor(d1) / entry_adj - 1.0
                net = gross - cost
                sleeve_cash[sleeve] *= 1.0 + net
                record["exit_date"] = day
                record["exit_price"] = round(fill, 6)
                record["exit_reason"] = "stop_loss"
                record["gross_return"] = round(gross, 6)
                record["net_return"] = round(net, 6)
                record["executable"] = True
                trades.append(record)
                consecutive_stops += 1
                continue
            open_positions.append({
                "trade_date": cand["trade_date"],
                "ts_code": cand["ts_code"],
                "name": cand["name"],
                "rank_in_day": cand["rank_in_day"],
                "total_score": cand["total_score"],
                "circ_mv_yi": cand["circ_mv_yi"],
                "sleeve": sleeve,
                "d1_trade_date": day,
                "d1_open": record["d1_open"],
                "d1_low": record["d1_low"],
                "entry_price": record["entry_price"],
                "stop_trigger_price": record["stop_trigger_price"],
                "exit_date": None,
                "exit_price": None,
                "exit_reason": None,
                "gross_return": None,
                "net_return": None,
                "one_word_limit_up_unbuyable": False,
                "one_word_limit_down_unsellable": False,
                "no_d1_price": False,
                "corporate_action_unresolved": False,
                "held_over": False,
                "executable": False,
                "circuit_breaker_skip": False,
                "skipped_reason": "",
                "sell_date": cand["d2_date"],
                "entry_adj": entry_adj,
            })

        # 3) 日终市值（持仓按收盘价 MTM，成本在卖出日一次性扣除）
        open_by_sleeve: dict[int, Mapping[str, Any]] = {
            pos["sleeve"]: pos for pos in open_positions
        }
        sleeve_values: list[float] = []
        for sleeve in range(sleeves):
            pos = open_by_sleeve.get(sleeve)
            if pos is None:
                sleeve_values.append(sleeve_cash[sleeve])
                continue
            day_px = day_map.get((day, pos["ts_code"]))
            if day_px is None or not has_prices(day_px):
                sleeve_values.append(sleeve_cash[sleeve])
                continue
            mark = as_float(day_px["close"]) * _adj_factor(day_px)
            if not mark:
                sleeve_values.append(sleeve_cash[sleeve])
                continue
            mtm_return = mark / pos["entry_adj"] - 1.0
            sleeve_values.append(sleeve_cash[sleeve] * (1.0 + mtm_return))
        equity = sum(sleeve_values) / sleeves
        equity_series.append(equity)
        prev_equity = equity_series[-2] if len(equity_series) >= 2 else 1.0
        daily_return = equity / prev_equity - 1.0 if prev_equity else 0.0
        drawdown = equity / max(equity_series) - 1.0
        equity_rows.append({
            "trade_date": day,
            "sleeve0_value": round(sleeve_values[0], 6),
            "sleeve1_value": round(sleeve_values[1], 6) if sleeves > 1 else None,
            "account_equity": round(equity, 6),
            "daily_return": round(daily_return, 6),
            "drawdown": round(drawdown, 6),
            "n_open_positions": len(open_positions),
            "circuit_breaker_active": index <= lockout_until_index,
            "circuit_breaker_reason": (
                lockout_reason if index <= lockout_until_index else ""
            ),
        })

        # 4) 熔断检查（同 v1 冻结引擎）
        if consecutive_stops >= breaker_n:
            lockout_until_index = index + breaker_days
            lockout_reason = "consecutive_stop_loss_3"
            consecutive_stops = 0
        if len(equity_series) >= dd_lookback:
            window = equity_series[-dd_lookback:]
            if equity / max(window) - 1.0 <= -dd_breaker:
                month = day[:6]
                month_end = max(
                    (i for i, d in enumerate(calendar) if d[:6] == month),
                    default=index,
                )
                candidate_end = max(month_end, index + breaker_days)
                if candidate_end > lockout_until_index:
                    lockout_until_index = candidate_end
                    lockout_reason = "monthly_drawdown_12pct"

    trades = sorted(trades, key=lambda t: (t["trade_date"], t["ts_code"]))
    return trades, equity_rows


def simulate_d2_open_exit_account(
    candidates: pd.DataFrame,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    sh_cum20: Mapping[str, float | None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """D+2 开盘出口主账户；市场状态空仓纪律与 v1.2 一致（skip=["up"]）。"""
    candidates = candidates[
        (~candidates["excluded"]) & candidates["is_top2"]
        & (candidates["rank_in_day"] == 1)
    ].reset_index(drop=True)
    skip_states = set(contract["execution"].get("market_state_skip") or [])
    if not skip_states or sh_cum20 is None:
        trades, equity = _simulate_d2_open_exit_v1(
            candidates, day_map, calendar, contract
        )
        for trade in trades:
            trade.setdefault("market_state_skip", False)
        return trades, equity

    date_index = {date: index for index, date in enumerate(calendar)}
    skip_records: list[dict[str, Any]] = []
    keep_mask: list[bool] = []
    for row in candidates.itertuples(index=False):
        state = market_state(sh_cum20.get(str(row.trade_date)), contract)
        if state in skip_states:
            d1_date = next_n_days(
                calendar, date_index, str(row.trade_date), 1
            )
            record = _trade_record({
                "trade_date": row.trade_date,
                "ts_code": row.ts_code,
                "name": row.name,
                "rank_in_day": row.rank_in_day,
                "total_score": row.total_score,
                "circ_mv_yi": row.circ_mv_yi,
                "d1_trade_date": d1_date,
            }, contract)
            record["market_state_skip"] = True
            record["skipped_reason"] = "market_state_up"
            skip_records.append(record)
            keep_mask.append(False)
        else:
            keep_mask.append(True)
    keep = candidates[keep_mask].reset_index(drop=True)
    trades, equity = _simulate_d2_open_exit_v1(
        keep, day_map, calendar, contract
    )
    for trade in trades:
        trade.setdefault("market_state_skip", False)
    trades = sorted(
        trades + skip_records,
        key=lambda trade: (str(trade["trade_date"]), str(trade["ts_code"])),
    )
    return trades, equity


# ---------------------------------------------------------------------------
# 滚动窗口 / 对照线统计
# ---------------------------------------------------------------------------

def rolling_windows_v3(
    cands: pd.DataFrame,
    eligible: pd.DataFrame,
    mother: Mapping[tuple[str, str], dict[str, Any]],
    trades: list[dict[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    layer: str,
) -> list[dict[str, Any]]:
    """v3 分层滚动窗口（60/20）：过滤作用面 + 母样本/中性 top2 净收益 + 截断键相关。"""
    window_cfg = contract["window"]
    length = int(window_cfg["length_trading_days"])
    step = int(window_cfg["step_trading_days"])
    rows: list[dict[str, Any]] = []
    layer_trades = [t for t in trades if t.get("layer") == layer]
    executable_by_date = {
        t["trade_date"] for t in layer_trades if t["executable"]
    }
    skipped_by_date = {
        t["trade_date"] for t in layer_trades if t.get("market_state_skip")
    }
    layer_cands = cands[cands["layer"] == layer]
    win_elig_all = eligible[eligible["layer"] == layer]
    for window_id, start in enumerate(
            range(0, len(calendar) - length + 1, step)):
        end = start + length
        days = set(calendar[start:end])
        win_full = layer_cands[layer_cands["trade_date"].isin(days)]
        win_elig = win_elig_all[win_elig_all["trade_date"].isin(days)]
        n_eligible = int(len(win_elig))
        n_top2 = int(win_elig["is_top2"].sum())
        n_top1_executable = sum(1 for date in days if date in executable_by_date)
        n_market_state_skipped = sum(
            1 for date in days if date in skipped_by_date
        )
        mother_returns: list[float] = []
        for row in win_elig.itertuples(index=False):
            value = mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return"
            )
            if value is not None:
                mother_returns.append(float(value))
        top2_returns = [
            float(value) for row in win_elig.itertuples(index=False)
            if row.is_top2
            for value in [mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return")]
            if value is not None
        ]
        mean_mother = (
            sum(mother_returns) / len(mother_returns) if mother_returns else None
        )
        mean_top2 = sum(top2_returns) / len(top2_returns) if top2_returns else None
        corr_amount = None
        if len(win_elig) >= 3:
            corr_amount = _safe_spearman(
                win_elig["amount_yi"],
                win_elig.apply(
                    lambda row: mother.get(
                        (row.trade_date, row.ts_code), {}
                    ).get("mother_net_return"),
                    axis=1,
                ),
            )
        rows.append({
            "layer": layer,
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[end - 1],
            "n_trading_days": length,
            "n_eligible": n_eligible,
            "n_top2": n_top2,
            "n_mother_executable": len(mother_returns),
            "n_top1_executable": n_top1_executable,
            "n_market_state_skipped": n_market_state_skipped,
            "n_filter_overheat": int(win_full["filter_overheat"].sum()),
            "n_filter_dispersion": int(win_full["filter_dispersion"].sum()),
            "n_filtered": int(win_full["filtered"].sum()),
            "mother_mean_net": mean_mother,
            "mother_median_net": _median_of(mother_returns),
            "top2_mean_net": mean_top2,
            "discrimination_gap": (
                round(mean_top2 - mean_mother, 6)
                if mean_top2 is not None and mean_mother is not None else None
            ),
            "corr_amount_yi": corr_amount,
        })
    return rows


def line_stats_row(
    layer: str,
    line: str,
    trades: list[dict[str, Any]],
    equity: list[dict[str, Any]],
    contract: Mapping[str, Any],
    note: str = "",
) -> dict[str, Any]:
    """单层单线描述性统计（成交/净值/回撤），不判门禁。"""
    executable = [t for t in trades if t["executable"]]
    net = [float(t["net_return"]) for t in executable]
    mean = sum(net) / len(net) if net else None
    drawdowns = [float(r["drawdown"]) for r in equity]
    max_dd = min(drawdowns) if drawdowns else None
    final_equity = float(equity[-1]["account_equity"]) if equity else None
    return {
        "layer": layer,
        "line": line,
        "n_candidate_days": len({t["trade_date"] for t in trades}),
        "n_trades": len(trades),
        "n_executable": len(executable),
        "mean_net": round(mean, 6) if mean is not None else None,
        "median_net": _median_of(net),
        "sum_net": round(sum(net), 6) if net else None,
        "win_rate": (
            round(sum(1 for v in net if v > 0) / len(net), 6) if net else None
        ),
        "final_equity": final_equity,
        "max_drawdown": max_dd,
        "note": note,
    }


def hypothesis_lines_stats(
    trades_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    equity_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    contract: Mapping[str, Any],
    m5_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """对照线描述性统计（每层 × 线）：main/d2_open_exit 复算 + m5_baseline 引用。"""
    min_executable = int(contract["gates"]["min_executable_trades"])
    rows: list[dict[str, Any]] = []
    for layer in LAYERS:
        for line in ("main", "d2_open_exit"):
            trades = trades_by_line.get((layer, line), [])
            equity = equity_by_line.get((layer, line), [])
            if line == "main":
                note = (
                    f"v3 主口径（判 g1–g6）；min_executable={min_executable}"
                )
                if len([t for t in trades if t["executable"]]) < min_executable:
                    note += "；成交不足 30 笔仅描述"
            else:
                note = (
                    f"描述性对照线（V3-B，T+1 合规 D+2 开盘卖出，不判门禁）；"
                    f"min_executable={min_executable}"
                )
                if len([t for t in trades if t["executable"]]) < min_executable:
                    note += "；成交不足 30 笔仅描述"
            rows.append(line_stats_row(layer, line, trades, equity, contract,
                                       note=note))
    if m5_rows:
        rows.extend(m5_rows)
    return rows


def m5_baseline_stats(
    trades: pd.DataFrame,
    equity: pd.DataFrame,
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """M5 基线参考行：由 v2 报告冻结 trades/equity CSV（line=baseline）按层复算。

    数字已验收于 walk_forward_v2（提交 527d131），此处只引用不重跑；行哈希由
    构建器统一计算，v3 验收器按同一冻结输入复核。
    """
    rows: list[dict[str, Any]] = []
    baseline = trades[trades["line"] == "baseline"]
    baseline_equity = equity[equity["line"] == "baseline"]
    for layer in LAYERS:
        layer_trades = baseline[baseline["layer"] == layer]
        layer_equity = baseline_equity[baseline_equity["layer"] == layer]
        executable = layer_trades[
            layer_trades["executable"].astype(str).eq("True")
        ]
        net = pd.to_numeric(executable["net_return"], errors="coerce") \
            .dropna().tolist()
        drawdowns = pd.to_numeric(
            layer_equity["drawdown"], errors="coerce"
        ).dropna().tolist()
        rows.append({
            "layer": layer,
            "line": "m5_baseline",
            "n_candidate_days": int(layer_trades["trade_date"].nunique()),
            "n_trades": int(len(layer_trades)),
            "n_executable": len(net),
            "mean_net": round(sum(net) / len(net), 6) if net else None,
            "median_net": _median_of(net),
            "sum_net": round(sum(net), 6) if net else None,
            "win_rate": (
                round(sum(1 for v in net if v > 0) / len(net), 6)
                if net else None
            ),
            "final_equity": (
                float(layer_equity.iloc[-1]["account_equity"])
                if len(layer_equity) else None
            ),
            "max_drawdown": min(drawdowns) if drawdowns else None,
            "note": (
                "M5 基线对照（v2 池无过滤 + amount_yi top1 + v1.2 执行，"
                "数字已验收于 walk_forward_v2，不重跑，仅对照）"
            ),
        })
    return rows
