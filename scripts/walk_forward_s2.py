"""离线可测的 walk-forward S2 打板时点计算模块（不连库、无 IO）。

设计依据：docs/BOARD_LADDER_S2_TIMING_DESIGN.md（S2 打板时点预判，2026-08-15）
与 docs/WALK_FORWARD_S2_DESIGN.md（完整引擎设计）、schemas/walk_forward_s2.json。
候选 = v2 三层连板池冻结件（99cc8b8，manifest 430742fc...b5279）中
theme_leader==True 的合格行（每日全市场市值占比最大题材内 concept_u_rank==1）；
主口径 = 题材领涨 + 过热日空仓（max_board_height>=7）+ T 日 up_limit 排队买入 →
T+1 卖出（v1.2 冻结纪律：止损 3%/双槽/熔断/成本 20bp/市场状态空仓），弹性门禁
e1-e6 判定（S0 已拍板）。对照线：no_overheat（不过热过滤）+ t1_open_exit
（T+1 开盘卖，S2-B）。

数据质量红线（U13）：收益一律用对称复权——T 或 T+1 任一 adj_factor 缺失/非正 →
两侧按原始价（1 天持有 + 价格连续性已通过，原始价即真实收益）；本模块禁止复制
v1-v3 引擎的单侧兜底语义（_adj_factor 单侧缺失兜底 1.0 曾在 2026-07-27 单日
虚增 +1666% 假收益）。

共享 v1/v1.2/v2/v3 模块的撮合/熔断/分组/基准函数，只读引用，不修改冻结件。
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


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_s2.json"

LAYERS = ("L1", "L2", "L3")
GATE_LINES = ("main",)
DESCRIPTIVE_LINES = ("no_overheat", "t1_open_exit")
ALL_LINES = GATE_LINES + DESCRIPTIVE_LINES

SKIP_REASON_MARKET_STATE = "market_state_up"


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward s2 契约版本不是 1")
    return contract


def to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _join_reasons(existing: str, new_reasons: list[str]) -> str:
    parts = [part for part in [existing] + new_reasons if part]
    return ";".join(parts)


def apply_overheat_filter(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> tuple[pd.DataFrame, dict[str, int]]:
    """S1 降级后的前置过滤：过热日（当日市场最高板 >=7）该日题材领涨空仓。

    只写 filter_overheat 标志，不改动冻结的 excluded（v2 原义保留）；
    main/t1_open_exit 行候选 = ~excluded & ~filter_overheat，
    no_overheat 行候选 = ~excluded。
    """
    out = frame.copy()
    out["filter_overheat"] = False
    rule = contract["filters"]["s2_overheat"]
    threshold = int(rule["threshold"])
    mbh = to_numeric(out[rule["column"]])
    eligible = out["excluded"] == False  # noqa: E712
    overheat_days = set(
        out.loc[eligible & (mbh >= threshold), "trade_date"]
    )
    overheat = eligible & out["trade_date"].isin(overheat_days)
    out.loc[overheat, "filter_overheat"] = True
    counts = {
        "pool_rows": int(len(out)),
        "eligible_v2": int(eligible.sum()),
        "filter_overheat_rows": int(overheat.sum()),
        "overheat_days": len(overheat_days),
        "eligible_final": int((~out["excluded"] & ~overheat).sum()),
    }
    return out, counts


def mark_selection(frame: pd.DataFrame) -> pd.DataFrame:
    """S2 选择 = 题材领涨本身：所有池行 rank_in_day=1、is_top2=True。"""
    out = frame.copy()
    out["rank_in_day"] = 1
    out["is_top2"] = True
    return out


def line_candidates(frame: pd.DataFrame, line: str) -> pd.DataFrame:
    """线候选：main/t1_open_exit = 合格且不过热；no_overheat = 仅合格。"""
    eligible = ~frame["excluded"]
    if line == "no_overheat":
        mask = eligible
    else:
        mask = eligible & ~frame["filter_overheat"]
    return frame[mask].reset_index(drop=True)


# ---------------------------------------------------------------------------
# 对称复权（U13 强制）
# ---------------------------------------------------------------------------

def _adj_pair(
    t: Mapping[str, Any], d1: Mapping[str, Any]
) -> tuple[float, float, bool]:
    """对称 adj：任一缺失/非正 → 两侧 1.0（原始价），返回 (adj_t, adj_d1, sym)。"""
    def _valid(day: Mapping[str, Any]) -> bool:
        value = as_float(day.get("adj_factor"))
        return value is not None and value > 0

    symmetric_raw = not (_valid(t) and _valid(d1))
    if symmetric_raw:
        return 1.0, 1.0, True
    return _adj_factor(t), _adj_factor(d1), False


# ---------------------------------------------------------------------------
# 母样本净收益（T 日 up_limit 买 → T+1 卖，含止损与成本，对称 adj）
# ---------------------------------------------------------------------------

def s2_mother_map(
    eligible: pd.DataFrame,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> dict[tuple[str, str], dict[str, Any]]:
    """复刻 s2_timing_precheck.simulate 的母样本口径（不判一字不可买）。

    T+1 low <= up_limit*0.97 → 止损卖（fill=min(trigger*(1-slip), low)）；
    否则 T+1 收盘卖；单边成本 20bp；对称 adj。跳过原因与预判统计一致。
    """
    params = contract["execution"]
    cost = float(params["cost_bps"]) / 10000.0
    stop_pct = float(params["stop_loss_pct"])
    slip = float(params["stop_slippage"])
    continuity = float(params["corporate_action_continuity_tolerance"])
    date_index = {date: index for index, date in enumerate(calendar)}
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in eligible.itertuples(index=False):
        key = (row.trade_date, row.ts_code)
        t = day_map.get(key)
        record: dict[str, Any] = {
            "mother_net_return": None,
            "no_up_limit": False,
            "no_t1_trading_day": False,
            "no_t1_price": False,
            "corporate_action_unresolved": False,
            "adj_symmetric_raw": False,
        }
        if t is None or t.get("up_limit") is None:
            record["no_up_limit"] = True
            out[key] = record
            continue
        up_limit = as_float(t["up_limit"])
        d1_date = next_n_days(calendar, date_index, row.trade_date, 1)
        if d1_date is None:
            record["no_t1_trading_day"] = True
            out[key] = record
            continue
        d1 = day_map.get((d1_date, row.ts_code))
        if d1 is None or d1.get("low") is None or d1.get("close") is None:
            record["no_t1_price"] = True
            out[key] = record
            continue
        if unresolved_corporate_action(t, d1, continuity):
            record["corporate_action_unresolved"] = True
            out[key] = record
            continue
        adj_t, adj_d1, symmetric_raw = _adj_pair(t, d1)
        record["adj_symmetric_raw"] = symmetric_raw
        trigger = up_limit * (1.0 - stop_pct)
        low = as_float(d1["low"])
        if low is not None and low <= trigger:
            fill = min(trigger * (1.0 - slip), low)
        else:
            fill = as_float(d1["close"])
        gross = fill * adj_d1 / (up_limit * adj_t) - 1.0
        record["mother_net_return"] = round(gross - cost, 6)
        out[key] = record
    return out


# ---------------------------------------------------------------------------
# T 日打板主账户回放（T 日 up_limit 买入 → T+1 卖出）
# ---------------------------------------------------------------------------

def _s2_trade_record(
    cand: Mapping[str, Any], contract: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "trade_date": cand["trade_date"],
        "ts_code": cand["ts_code"],
        "name": cand.get("name", ""),
        "rank_in_day": cand.get("rank_in_day"),
        "sleeve": None,
        "entry_date": None,
        "d1_trade_date": cand.get("d1_trade_date"),
        "entry_price": None,
        "stop_trigger_price": None,
        "exit_date": None,
        "exit_price": None,
        "exit_reason": None,
        "gross_return": None,
        "net_return": None,
        "adj_t": None,
        "adj_d1": None,
        "one_word_limit_up_unbuyable": False,
        "no_up_limit": False,
        "no_t1_trading_day": False,
        "no_t1_price": False,
        "corporate_action_unresolved": False,
        "market_state_skip": False,
        "circuit_breaker_skip": False,
        "held_over": False,
        "executable": False,
        "skipped_reason": "",
        "adj_symmetric_raw": False,
    }


def _simulate_s2_account_v1(
    candidates: pd.DataFrame,
    line: str,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """主账户双槽回放：候选 T 日 up_limit 排队买入 → T+1 卖出。

    main/no_overheat：T+1 low <= up_limit*0.97 → 止损卖（fill=min(trigger*(1-slip),
    low)，保守口径），否则 T+1 收盘卖。t1_open_exit：T+1 开盘直接卖（无盘中止损）。
    T+1 一字跌停/无价 → held_over 不可成交（executable=False，v1 冻结语义，移除仓位）。
    T 日一字板（open 与 low 均贴近 up_limit）→ 不可买（排不进）。熔断/双槽/成本与
    v1.2 冻结一致；收益用对称 adj（U13）。
    """
    candidates = candidates[
        (~candidates["excluded"])
        & (candidates["is_top2"])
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
        d1_date = next_n_days(calendar, date_index, str(row.trade_date), 1)
        cand_rows.append({
            "trade_date": str(row.trade_date),
            "ts_code": str(row.ts_code),
            "name": row.name,
            "rank_in_day": row.rank_in_day,
            "d1_trade_date": d1_date,
        })
    by_day: dict[str, list[dict[str, Any]]] = {}
    for cand in cand_rows:
        by_day.setdefault(cand["trade_date"], []).append(cand)

    sleeve_cash = [1.0] * sleeves
    open_positions: list[dict[str, Any]] = []
    equity_series: list[float] = []
    equity_rows: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    consecutive_stops = 0
    lockout_until_index = -1
    lockout_reason = ""
    trade_ordinal = 0

    for index, day in enumerate(calendar):
        # 1) T+1 到期持仓卖出
        remaining: list[dict[str, Any]] = []
        for pos in open_positions:
            if pos["sell_date"] != day:
                remaining.append(pos)
                continue
            d1 = day_map.get((day, pos["ts_code"]))
            if d1 is None or not has_prices(d1):
                pos["held_over"] = True
                pos["exit_reason"] = "held_over_no_price"
                pos["executable"] = False
                trades.append(pos)
                continue
            if one_word_limit_down(d1, tolerance):
                pos["held_over"] = True
                pos["exit_reason"] = "d1_one_word_limit_down"
                pos["executable"] = False
                trades.append(pos)
                continue
            if line == "t1_open_exit":
                exit_price = as_float(d1["open"])
                exit_reason = "d1_open"
            else:
                low = as_float(d1["low"])
                trigger = pos["stop_trigger_price"]
                if low is not None and low <= trigger:
                    exit_price = min(trigger * (1.0 - slip), low)
                    exit_reason = "stop_loss"
                else:
                    exit_price = as_float(d1["close"])
                    exit_reason = "d1_close"
            gross = exit_price * pos["adj_exit"] / pos["entry_adj"] - 1.0
            net = gross - cost
            sleeve_cash[pos["sleeve"]] *= 1.0 + net
            pos["exit_date"] = day
            pos["exit_price"] = round(exit_price, 6)
            pos["exit_reason"] = exit_reason
            pos["gross_return"] = round(gross, 6)
            pos["net_return"] = round(net, 6)
            pos["executable"] = True
            trades.append(pos)
            if exit_reason == "stop_loss":
                consecutive_stops += 1
            else:
                consecutive_stops = 0
        open_positions = remaining

        # 2) 当日 T 日买入（题材领涨在 T 收盘确认后按 up_limit 排队成交）
        for cand in sorted(by_day.get(day, []), key=lambda c: c["ts_code"]):
            record = _s2_trade_record(cand, contract)
            if index <= lockout_until_index:
                record["circuit_breaker_skip"] = True
                record["skipped_reason"] = f"lockout_{lockout_reason}"
                trades.append(record)
                continue
            t = day_map.get((day, cand["ts_code"]))
            if t is None or t.get("up_limit") is None:
                record["no_up_limit"] = True
                trades.append(record)
                continue
            up_limit = as_float(t["up_limit"])
            if one_word_limit_up(t, tolerance):
                record["one_word_limit_up_unbuyable"] = True
                trades.append(record)
                continue
            d1_date = cand["d1_trade_date"]
            if d1_date is None:
                record["no_t1_trading_day"] = True
                trades.append(record)
                continue
            d1 = day_map.get((d1_date, cand["ts_code"]))
            if d1 is None or not has_prices(d1):
                record["no_t1_price"] = True
                trades.append(record)
                continue
            if unresolved_corporate_action(t, d1, continuity):
                record["corporate_action_unresolved"] = True
                trades.append(record)
                continue
            adj_t, adj_d1, symmetric_raw = _adj_pair(t, d1)
            record["adj_symmetric_raw"] = symmetric_raw
            sleeve = trade_ordinal % sleeves
            trade_ordinal += 1
            record["sleeve"] = sleeve
            record["entry_date"] = day
            record["d1_trade_date"] = d1_date
            record["entry_price"] = up_limit
            trigger = up_limit * (1.0 - stop_pct)
            record["stop_trigger_price"] = round(trigger, 6)
            record["adj_t"] = adj_t
            record["adj_d1"] = adj_d1
            entry_adj = up_limit * adj_t
            open_positions.append({
                "trade_date": cand["trade_date"],
                "ts_code": cand["ts_code"],
                "name": cand["name"],
                "rank_in_day": cand["rank_in_day"],
                "sleeve": sleeve,
                "sell_date": d1_date,
                "entry_date": day,
                "d1_trade_date": d1_date,
                "entry_price": up_limit,
                "stop_trigger_price": round(trigger, 6),
                "exit_date": None,
                "exit_price": None,
                "exit_reason": None,
                "gross_return": None,
                "net_return": None,
                "adj_t": adj_t,
                "adj_d1": adj_d1,
                "one_word_limit_up_unbuyable": False,
                "no_up_limit": False,
                "no_t1_trading_day": False,
                "no_t1_price": False,
                "corporate_action_unresolved": False,
                "market_state_skip": False,
                "circuit_breaker_skip": False,
                "held_over": False,
                "executable": False,
                "skipped_reason": "",
                "adj_symmetric_raw": symmetric_raw,
                "entry_adj": entry_adj,
                "adj_exit": adj_d1,
            })

        # 3) 日终市值（持仓按当日收盘价 MTM，成本在卖出日一次性扣除）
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

    trades = sorted(trades, key=lambda t: (str(t["trade_date"]), str(t["ts_code"])))
    return trades, equity_rows


def simulate_s2_account(
    candidates: pd.DataFrame,
    line: str,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    sh_cum20: Mapping[str, float | None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """T 日打板主账户；市场状态空仓纪律与 v1.2 一致（skip=["up"]）。

    市场状态按信号日 T 收盘口径判定（sh_cum20[T]，T 收盘决策完全可观测；
    成交假设为 T 收盘竞价/排队按 up_limit 成交，见契约 replay_assumption）。
    """
    candidates = candidates[
        (~candidates["excluded"])
        & (candidates["is_top2"])
        & (candidates["rank_in_day"] == 1)
    ].reset_index(drop=True)
    skip_states = set(contract["execution"].get("market_state_skip") or [])
    if not skip_states or sh_cum20 is None:
        trades, equity = _simulate_s2_account_v1(
            candidates, line, day_map, calendar, contract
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
            record = _s2_trade_record({
                "trade_date": str(row.trade_date),
                "ts_code": str(row.ts_code),
                "name": row.name,
                "rank_in_day": row.rank_in_day,
                "d1_trade_date": d1_date,
            }, contract)
            record["market_state_skip"] = True
            record["skipped_reason"] = SKIP_REASON_MARKET_STATE
            skip_records.append(record)
            keep_mask.append(False)
        else:
            keep_mask.append(True)
    keep = candidates.loc[keep_mask].reset_index(drop=True)
    trades, equity = _simulate_s2_account_v1(
        keep, line, day_map, calendar, contract
    )
    for trade in trades:
        trade.setdefault("market_state_skip", False)
    trades = sorted(
        trades + skip_records,
        key=lambda trade: (str(trade["trade_date"]), str(trade["ts_code"])),
    )
    return trades, equity


# ---------------------------------------------------------------------------
# 弹性口径统计与门禁
# ---------------------------------------------------------------------------

def elastic_stats(net_values: list[float]) -> dict[str, Any]:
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
        "median": _median_of(values),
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


def compute_gates_elastic(
    executable_trades: list[dict[str, Any]],
    all_trades: list[dict[str, Any]],
    equity_rows: list[dict[str, Any]],
    n_trading_days: int,
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """弹性门禁 e1-e6（S0 拍板口径，每层 main 线独立判定）。"""
    gates_cfg = contract["gates"]["elastic"]
    net_values = [float(t["net_return"]) for t in executable_trades]
    stats = elastic_stats(net_values)
    gates: list[dict[str, Any]] = []

    gates.append({
        "gate_id": "e1_mean_positive",
        "name": gates_cfg["e1_mean_positive"]["name"],
        "threshold": gates_cfg["e1_mean_positive"]["threshold"],
        "value": f"mean={stats['mean']:.6f}" if stats.get("mean") is not None
        else "no_executable_trades",
        "passed": bool(
            net_values and stats.get("mean") is not None
            and stats["mean"] > 0
        ),
        "evidence": f"executable_trades={len(net_values)}",
    })
    gates.append({
        "gate_id": "e2_profit_factor",
        "name": gates_cfg["e2_profit_factor"]["name"],
        "threshold": gates_cfg["e2_profit_factor"]["threshold"],
        "value": (f"profit_factor={stats['profit_factor']:.6f}"
                  if stats.get("profit_factor") is not None
                  else "no_positive_or_no_negative"),
        "passed": bool(
            net_values and stats.get("profit_factor") is not None
            and stats["profit_factor"] >= 1.0
        ),
        "evidence": f"executable_trades={len(net_values)}",
    })
    gates.append({
        "gate_id": "e3_payoff_ratio",
        "name": gates_cfg["e3_payoff_ratio"]["name"],
        "threshold": gates_cfg["e3_payoff_ratio"]["threshold"],
        "value": (f"payoff_ratio={stats['payoff_ratio']:.6f}"
                  if stats.get("payoff_ratio") is not None
                  else "no_negative_trades"),
        "passed": bool(
            net_values and stats.get("payoff_ratio") is not None
            and stats["payoff_ratio"] >= 1.0
        ),
        "evidence": f"executable_trades={len(net_values)}",
    })

    drawdowns = [float(r["drawdown"]) for r in equity_rows]
    max_drawdown = min(drawdowns) if drawdowns else None
    threshold_dd = float(gates_cfg["e4_max_drawdown"]["threshold"])
    gates.append({
        "gate_id": "e4_max_drawdown",
        "name": gates_cfg["e4_max_drawdown"]["name"],
        "threshold": f"drawdown >= -{threshold_dd:.4f}",
        "value": (f"max_drawdown={max_drawdown:.6f}"
                  if max_drawdown is not None else "no_equity"),
        "passed": bool(
            max_drawdown is not None and max_drawdown >= -threshold_dd
        ),
        "evidence": f"equity_days={len(equity_rows)}",
    })

    min_executable = int(gates_cfg["e5_min_executable_trades"]["threshold"])
    gates.append({
        "gate_id": "e5_min_executable_trades",
        "name": gates_cfg["e5_min_executable_trades"]["name"],
        "threshold": f"executable >= {min_executable}",
        "value": f"executable={len(net_values)}",
        "passed": bool(len(net_values) >= min_executable),
        "evidence": f"n_trading_days={n_trading_days}",
    })
    min_days = int(gates_cfg["e6_min_trading_days"]["threshold"])
    gates.append({
        "gate_id": "e6_min_trading_days",
        "name": gates_cfg["e6_min_trading_days"]["name"],
        "threshold": f"trading_days >= {min_days}",
        "value": f"trading_days={n_trading_days}",
        "passed": bool(n_trading_days >= min_days),
        "evidence": f"executable={len(net_values)}",
    })
    return gates


def line_stats_row_s2(
    layer: str,
    line: str,
    trades: list[dict[str, Any]],
    equity: list[dict[str, Any]],
    contract: Mapping[str, Any],
    note: str = "",
) -> dict[str, Any]:
    """单层单线弹性描述性统计（成交/净值/回撤/右尾），不判门禁。"""
    executable = [t for t in trades if t["executable"]]
    net = [float(t["net_return"]) for t in executable]
    stats = elastic_stats(net)
    drawdowns = [float(r["drawdown"]) for r in equity]
    max_dd = min(drawdowns) if drawdowns else None
    final_equity = float(equity[-1]["account_equity"]) if equity else None
    n_days = len(equity)
    annualized = None
    if final_equity is not None and final_equity > 0 and n_days > 0:
        annualized = round(final_equity ** (252.0 / n_days) - 1.0, 6)
    return {
        "layer": layer,
        "line": line,
        "n_candidate_days": len({t["trade_date"] for t in trades}),
        "n_trades": len(trades),
        "n_executable": len(executable),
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


def hypothesis_lines_stats_s2(
    trades_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    equity_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """每层 × 线弹性统计：main 判 e1-e6；no_overheat/t1_open_exit 仅描述。"""
    min_executable = int(contract["gates"]["elastic"]
                         ["e5_min_executable_trades"]["threshold"])
    rows: list[dict[str, Any]] = []
    for layer in LAYERS:
        for line in ALL_LINES:
            trades = trades_by_line.get((layer, line), [])
            equity = equity_by_line.get((layer, line), [])
            if line == "main":
                note = "S2 主口径（判弹性门禁 e1-e6）"
                if len([t for t in trades if t["executable"]]) < min_executable:
                    note += "；成交不足 30 笔仅描述"
            elif line == "no_overheat":
                note = "描述性对照线（无过热过滤，隔离过热效应，不判门禁）"
            else:
                note = "描述性对照线（S2-B：T+1 开盘卖，无盘中止损，不判门禁）"
            rows.append(line_stats_row_s2(layer, line, trades, equity,
                                          contract, note=note))
    return rows
