"""离线可测的 walk-forward S2+选择层×退出口径升级计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_S2_1_EVIDENCE.md（sel_f4 e1-e6 全过、sel_f6 成交层
否定、t1_open_exit 描述性显著）、docs/WALK_FORWARD_S2_2_DESIGN.md 与
schemas/walk_forward_s2_2.json。本模块是 walk_forward_s2.py 的薄扩展：
池/选择层/门禁完全复用 S2+选择层（题材领涨 + T 日 up_limit 买入 → T+1 卖
+ 弹性门禁 e1-e6），唯一升级点是**退出口径**（用户拍板，见 S2_1 证据 §5）：

- main       = S2-2 主判定基线（题材领涨 + 过热空仓 + **T+1 开盘卖，无盘中止损**）
- sel_f6     = main + limit_amount_ratio >= 冻结中位（U1 F6 封单强）
- sel_f4     = main + ll_first_time <= 冻结中位（U1 F4 首封早）
- sel_f2     = 退化线不实现：冻结候选 theme_leader 合格行 334/334 全为 top3
               （题材领涨蕴含 top3），与基线重合（契约 selection_layers 登记）
- no_overheat = 同 main（T+1 开盘卖）但不过热过滤（描述性，不判门禁）
- t1_close_exit = 原 S2 主口径复现（T+1 收盘卖 + 3% 盘中止损，描述性对照）

阈值锚点 = 冻结 v2 候选合格行（excluded=False，n=6,085）中位，可在冻结
candidates.csv.gz 上复现（无需数据库）；验收器会从冻结 CSV 重算中位并与契约
交叉核对。数据质量红线（U13 对称 adj）与 S2 完全一致。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward import (
    _adj_factor,
    has_prices,
    market_state,
    next_n_days,
    one_word_limit_down,
    one_word_limit_up,
)
from walk_forward_s2 import (  # noqa: F401  (复用全部 S2 池/选择/门禁函数)
    DESCRIPTIVE_LINES as DESCRIPTIVE_LINES,
    LAYERS as LAYERS,
    SKIP_REASON_MARKET_STATE as SKIP_REASON_MARKET_STATE,
    _adj_pair,
    _s2_trade_record,
    apply_overheat_filter,
    compute_gates_elastic,
    elastic_stats,
    line_stats_row_s2,
    load_contract as _load_contract_s2,
    mark_selection,
    s2_mother_map,
    to_numeric,
    unresolved_corporate_action,
)
from walk_forward_s2 import as_float  # noqa: F401


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_s2_2.json"

# 门禁线 = S2-2 基线（T+1 开盘卖）+ U1 选择层；描述线 = 对照线
GATE_LINES = ("main", "sel_f6", "sel_f4")
DESCRIPTIVE_LINES = ("no_overheat", "t1_close_exit")
ALL_LINES = GATE_LINES + DESCRIPTIVE_LINES
SELECTION_LINES = ("sel_f6", "sel_f4")


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    contract = _load_contract_s2(path)
    if contract.get("dataset") != "walk_forward_s2_2":
        raise RuntimeError("契约 dataset 不是 walk_forward_s2_2")
    return contract


def apply_selection(
    frame: pd.DataFrame, contract: Mapping[str, Any]
) -> pd.DataFrame:
    """按契约 selection_layers 冻结阈值写 sel_f6/sel_f4 布尔列（全池行）。

    sel_f6 = limit_amount_ratio >= 冻结中位；sel_f4 = ll_first_time <= 冻结中位；
    缺失值一律 False（不进选择线候选，计数在池走查可见）。
    """
    out = frame.copy()
    layers = contract["selection_layers"]
    med_lr = float(layers["medians_anchor"]["limit_amount_ratio_median"])
    med_ft = float(layers["medians_anchor"]["ll_first_time_median"])
    lr = to_numeric(out["limit_amount_ratio"])
    ft = to_numeric(out["ll_first_time"])
    out["sel_f6"] = lr.notna() & (lr >= med_lr)
    out["sel_f4"] = ft.notna() & (ft <= med_ft)
    return out


def line_candidates(frame: pd.DataFrame, line: str) -> pd.DataFrame:
    """线候选：main/t1_close_exit = 合格且不过热；no_overheat = 仅合格；
    sel_f6/sel_f4 = 合格且不过热且命中选择层。"""
    eligible = ~frame["excluded"]
    if line == "no_overheat":
        mask = eligible
    else:
        mask = eligible & ~frame["filter_overheat"]
        if line == "sel_f6":
            mask = mask & frame["sel_f6"]
        elif line == "sel_f4":
            mask = mask & frame["sel_f4"]
    return frame[mask].reset_index(drop=True)


def _simulate_s2_account_v2(
    candidates: pd.DataFrame,
    line: str,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """主账户双槽回放：候选 T 日 up_limit 排队买入 → T+1 卖出。

    main/sel_f6/sel_f4/no_overheat：T+1 开盘直接卖（无盘中止损，S2-B 升级）。
    t1_close_exit：T+1 low <= up_limit*0.97 → 止损卖（fill=min(trigger*(1-slip),
    low)，保守口径），否则 T+1 收盘卖（原 S2 主口径复现）。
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
            if line == "t1_close_exit":
                low = as_float(d1["low"])
                trigger = pos["stop_trigger_price"]
                if low is not None and low <= trigger:
                    exit_price = min(trigger * (1.0 - slip), low)
                    exit_reason = "stop_loss"
                else:
                    exit_price = as_float(d1["close"])
                    exit_reason = "d1_close"
            else:
                exit_price = as_float(d1["open"])
                exit_reason = "d1_open"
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
    """T 日打板主账户（T+1 开盘卖主判定线）；市场状态空仓纪律与 v1.2 一致。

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
        trades, equity = _simulate_s2_account_v2(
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
    trades, equity = _simulate_s2_account_v2(
        keep, line, day_map, calendar, contract
    )
    for trade in trades:
        trade.setdefault("market_state_skip", False)
    trades = sorted(
        trades + skip_records,
        key=lambda trade: (str(trade["trade_date"]), str(trade["ts_code"])),
    )
    return trades, equity


def hypothesis_lines_stats_s2_2(
    trades_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    equity_by_line: Mapping[tuple[str, str], list[dict[str, Any]]],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """每层 × 线弹性统计：main/sel_f6/sel_f4 判 e1-e6（T+1 开盘卖）；对照仅描述。"""
    min_executable = int(contract["gates"]["elastic"]
                         ["e5_min_executable_trades"]["threshold"])
    rows: list[dict[str, Any]] = []
    for layer in LAYERS:
        for line in ALL_LINES:
            trades = trades_by_line.get((layer, line), [])
            equity = equity_by_line.get((layer, line), [])
            if line == "main":
                note = "S2-2 主口径基线（T+1 开盘卖，判弹性门禁 e1-e6）"
            elif line == "sel_f6":
                note = "U1 选择层：+封单强（limit_amount_ratio>=冻结中位，T+1 开盘卖，判弹性门禁 e1-e6）"
            elif line == "sel_f4":
                note = "U1 选择层：+首封早（ll_first_time<=冻结中位，T+1 开盘卖，判弹性门禁 e1-e6）"
            elif line == "no_overheat":
                note = "描述性对照线（同 main 开盘卖，无过热过滤，隔离过热效应，不判门禁）"
            else:
                note = "描述性对照线（原 S2 主口径：T+1 收盘卖+3% 盘中止损，不判门禁）"
            if line in GATE_LINES:
                if len([t for t in trades if t["executable"]]) < min_executable:
                    note += "；成交不足 30 笔仅描述"
            rows.append(line_stats_row_s2(layer, line, trades, equity,
                                          contract, note=note))
    return rows
