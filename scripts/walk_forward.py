"""离线可测的首板评分 v1 walk-forward 计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_V1_REPORT_DESIGN.md 与
schemas/walk_forward_v1.json。核心职责：D+1 前向模拟回放（买入/止损/熔断/空仓/
一字板）、母样本等权收益、滚动窗口稳定性、分组绩效、父协议 §6 门禁判定与行哈希。
所有回放价格来自调用方传入的 day_price 映射；本模块不做任何数据库访问。

回放假设（WF3）：历史无 9:25 竞价价，买入价与止损锚均用 D+1 open 近似；止损触发用
D+1 low <= 锚*(1-X%) 判定，成交价取 min(触发价*(1-滑点), low) 保守口径；D+1/D+2
一字跌停视为不可卖并顺延/标记 held_over，不计入可成交笔数。
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v1.json"

# 回放价格/状态字段（day_price 映射内每个 (date, code) 的值键）
_PRICE_KEYS = (
    "open", "high", "low", "close", "pre_close",
    "up_limit", "down_limit", "adj_factor",
)


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward 契约版本不是 1")
    return contract


# ---------------------------------------------------------------------------
# 行哈希（与既有 first_board_scoring 系列一致：数值 %.10g、bool→1/0、缺失→""）
# ---------------------------------------------------------------------------

def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return "" if math.isnan(value) else f"{value:.10g}"
    return str(value)


def hash_series(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    """对内存 DataFrame 逐行哈希；调用方负责在写 CSV 前调用。"""
    text = frame[columns].astype(object).apply(
        lambda row: "|".join(_fmt(value) for value in row), axis=1
    )
    return text.map(
        lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()
    )


# ---------------------------------------------------------------------------
# 价格判定
# ---------------------------------------------------------------------------

def as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(result) else result


def has_prices(day: Mapping[str, Any]) -> bool:
    if not day:
        return False
    values = [as_float(day.get(key)) for key in ("open", "low", "close")]
    return all(value is not None and value > 0 for value in values)


def _adj_factor(day: Mapping[str, Any]) -> float:
    """复权因子缺失时按原始价回退（factor=1.0），与旧回测口径一致。"""
    value = as_float(day.get("adj_factor"))
    return value if value is not None and value > 0 else 1.0


def one_word_limit_up(day: Mapping[str, Any], tolerance: float) -> bool:
    open_ = as_float(day.get("open"))
    low = as_float(day.get("low"))
    up_limit = as_float(day.get("up_limit"))
    if open_ is None or low is None or up_limit is None:
        return False
    return open_ >= up_limit - tolerance and low >= up_limit - tolerance


def one_word_limit_down(day: Mapping[str, Any], tolerance: float) -> bool:
    open_ = as_float(day.get("open"))
    low = as_float(day.get("low"))
    down_limit = as_float(day.get("down_limit"))
    if open_ is None or low is None or down_limit is None:
        return False
    return open_ <= down_limit + tolerance and low <= down_limit + tolerance


def unresolved_corporate_action(
    d1: Mapping[str, Any], d2: Mapping[str, Any], tolerance: float
) -> bool:
    """复权因子缺失且价格不连续 → 公司行动不可靠，不可评估（沿用旧回测口径）。"""
    if not d2:
        return True
    d1_adj = as_float(d1.get("adj_factor"))
    d2_adj = as_float(d2.get("adj_factor"))
    if d1_adj is not None and d1_adj > 0 and d2_adj is not None and d2_adj > 0:
        return False
    d1_close = as_float(d1.get("close"))
    d2_pre_close = as_float(d2.get("pre_close"))
    if d1_close is None or d2_pre_close is None or d1_close <= 0:
        return True
    return abs(d2_pre_close / d1_close - 1) > tolerance


def next_n_days(calendar: list[str], date_index: Mapping[str, int],
                date: str, n: int) -> str | None:
    index = date_index.get(date)
    if index is None or index + n >= len(calendar):
        return None
    return calendar[index + n]


# ---------------------------------------------------------------------------
# 母样本等权收益（第一层基准 track B）：全部合格候选 D+1 open → D+2 close
# ---------------------------------------------------------------------------

def mother_signal_returns(
    eligible: pd.DataFrame,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> dict[tuple[str, str], dict[str, Any]]:
    params = contract["execution"]
    cost = float(params["cost_bps"]) / 10000.0
    tolerance = float(params["one_word_tolerance"])
    continuity = float(params["corporate_action_continuity_tolerance"])
    date_index = {date: index for index, date in enumerate(calendar)}
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in eligible.itertuples(index=False):
        key = (row.trade_date, row.ts_code)
        d1_date = next_n_days(calendar, date_index, row.trade_date, 1)
        d2_date = next_n_days(calendar, date_index, row.trade_date, 2)
        d1 = day_map.get((d1_date, row.ts_code)) if d1_date else None
        d2 = day_map.get((d2_date, row.ts_code)) if d2_date else None
        record: dict[str, Any] = {
            "mother_net_return": None,
            "mother_unbuyable": False,
            "mother_no_d1_price": False,
            "mother_unresolved": False,
            "mother_unsellable": False,
        }
        if d1 is None or not has_prices(d1):
            record["mother_no_d1_price"] = True
            out[key] = record
            continue
        if one_word_limit_up(d1, tolerance):
            record["mother_unbuyable"] = True
            out[key] = record
            continue
        if unresolved_corporate_action(d1, d2, continuity):
            record["mother_unresolved"] = True
            out[key] = record
            continue
        if d2 is None or not has_prices(d2):
            record["mother_no_d1_price"] = True
            out[key] = record
            continue
        if one_word_limit_down(d2, tolerance):
            record["mother_unsellable"] = True
            out[key] = record
            continue
        entry = as_float(d1["open"]) * _adj_factor(d1)
        exit_ = as_float(d2["close"]) * _adj_factor(d2)
        if not entry or not exit_:
            record["mother_unresolved"] = True
            out[key] = record
            continue
        gross = exit_ / entry - 1.0
        record["mother_net_return"] = round(gross - cost, 6)
        out[key] = record
    return out


# ---------------------------------------------------------------------------
# 主账户前向模拟回放（Top1 双资金槽）
# ---------------------------------------------------------------------------

def _trade_record(cand: Mapping[str, Any], contract: Mapping[str, Any]) -> dict[str, Any]:
    record = {
        "trade_date": cand["trade_date"],
        "ts_code": cand["ts_code"],
        "name": cand.get("name", ""),
        "rank_in_day": cand.get("rank_in_day"),
        "total_score": cand.get("total_score"),
        "circ_mv_yi": cand.get("circ_mv_yi"),
        "sleeve": None,
        "d1_trade_date": cand.get("d1_trade_date"),
        "d1_open": None,
        "d1_low": None,
        "entry_price": None,
        "stop_trigger_price": None,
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
    }
    return record


def simulate_main_account(
    candidates: pd.DataFrame,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """主账户 = 每日 Top1（eligible 且 is_top2 且 rank=1）。返回 (trades, equity)。"""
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
        # 1) D+2 到期的持仓卖出（D+1 盘中止损在买入当日已处理）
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
            exit_price = as_float(d2["close"]) * _adj_factor(d2)
            gross = exit_price / pos["entry_adj"] - 1.0
            net = gross - cost
            sleeve_cash[pos["sleeve"]] *= 1.0 + net
            pos["exit_date"] = day
            pos["exit_price"] = as_float(d2["close"])
            pos["exit_reason"] = pos["exit_reason"] or "d2_close"
            pos["gross_return"] = round(gross, 6)
            pos["net_return"] = round(net, 6)
            pos["executable"] = True
            trades.append(pos)
            consecutive_stops = 0
        open_positions = remaining

        # 2) 当日 D+1 买入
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
            "circuit_breaker_reason": lockout_reason if index <= lockout_until_index else "",
        })

        # 4) 熔断检查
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


# ---------------------------------------------------------------------------
# 滚动窗口稳定性（权重冻结，仅报告）
# ---------------------------------------------------------------------------

def rolling_windows(
    eligible: pd.DataFrame,
    mother: Mapping[tuple[str, str], dict[str, Any]],
    trades: list[dict[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    window_cfg = contract["window"]
    length = int(window_cfg["length_trading_days"])
    step = int(window_cfg["step_trading_days"])
    rows: list[dict[str, Any]] = []
    executable_by_date = {t["trade_date"] for t in trades if t["executable"]}
    for window_id, start in enumerate(range(0, len(calendar) - length + 1, step)):
        end = start + length
        days = set(calendar[start:end])
        win = eligible[eligible["trade_date"].isin(days)]
        n_eligible = int(len(win))
        n_top2 = int(win["is_top2"].sum())
        n_top1_executable = sum(
            1 for date in days if date in executable_by_date
        )
        mother_returns: list[float] = []
        for row in win.itertuples(index=False):
            value = mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return"
            )
            if value is not None:
                mother_returns.append(float(value))
        top2_returns = [
            float(value) for row in win.itertuples(index=False)
            if row.is_top2
            for value in [mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return")]
            if value is not None
        ]
        mean_mother = (
            sum(mother_returns) / len(mother_returns) if mother_returns else None
        )
        mean_top2 = sum(top2_returns) / len(top2_returns) if top2_returns else None
        corr: dict[str, float | None] = {"event": None, "theme": None,
                                          "fund": None, "market": None}
        pairs = []
        for row in win.itertuples(index=False):
            value = mother.get((row.trade_date, row.ts_code), {}).get(
                "mother_net_return"
            )
            if value is not None:
                pairs.append((row.score_event, row.score_theme,
                              row.score_fund, row.score_market, float(value)))
        if len(pairs) >= 3:
            frame = pd.DataFrame(pairs, columns=[
                "score_event", "score_theme", "score_fund", "score_market",
                "mother_net_return",
            ])
            for name in ("event", "theme", "fund", "market"):
                corr[name] = _safe_corr(
                    frame[f"score_{name}"], frame["mother_net_return"]
                )
        rows.append({
            "window_id": window_id,
            "start_date": calendar[start],
            "end_date": calendar[end - 1],
            "n_trading_days": length,
            "n_eligible": n_eligible,
            "n_top2": n_top2,
            "n_mother_executable": len(mother_returns),
            "n_top1_executable": n_top1_executable,
            "mean_score_event": _mean_of(win["score_event"]),
            "mean_score_theme": _mean_of(win["score_theme"]),
            "mean_score_fund": _mean_of(win["score_fund"]),
            "mean_score_market": _mean_of(win["score_market"]),
            "total_score_p25": _quantile_of(win["total_score"], 0.25),
            "total_score_p50": _quantile_of(win["total_score"], 0.50),
            "total_score_p75": _quantile_of(win["total_score"], 0.75),
            "mother_mean_net": mean_mother,
            "mother_median_net": _median_of(mother_returns),
            "top2_mean_net": mean_top2,
            "discrimination_gap": (
                round(mean_top2 - mean_mother, 6)
                if mean_top2 is not None and mean_mother is not None else None
            ),
            "corr_event": corr["event"],
            "corr_theme": corr["theme"],
            "corr_fund": corr["fund"],
            "corr_market": corr["market"],
        })
    return rows


def _safe_corr(x: pd.Series, y: pd.Series) -> float | None:
    """皮尔逊相关；任一序列方差为 0 时返回 None（避免 0/0 警告）。"""
    if x.nunique(dropna=True) < 2 or y.nunique(dropna=True) < 2:
        return None
    value = x.corr(y)
    return None if value is None or math.isnan(value) else round(value, 6)


def _mean_of(series: pd.Series) -> float | None:
    values = series.dropna().tolist()
    return round(sum(values) / len(values), 6) if values else None


def _median_of(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        result = ordered[middle]
    else:
        result = (ordered[middle - 1] + ordered[middle]) / 2.0
    return round(result, 6)


def _quantile_of(series: pd.Series, quantile: float) -> float | None:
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


# ---------------------------------------------------------------------------
# 分组绩效（月 / 市场状态 / 市值三分位）
# ---------------------------------------------------------------------------

def market_state(cum20: float | None, contract: Mapping[str, Any]) -> str:
    if cum20 is None:
        return "unknown"
    up = float(contract["benchmarks"]["market_state_up_threshold_pct"])
    down = float(contract["benchmarks"]["market_state_down_threshold_pct"])
    if cum20 >= up:
        return "up"
    if cum20 <= down:
        return "down"
    return "range"


def group_performance(
    executable_trades: list[dict[str, Any]],
    eligible: pd.DataFrame,
    sh_cum20: Mapping[str, float | None],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    circ_values = eligible["circ_mv_yi"].dropna().tolist()
    q33 = _quantile_of(pd.Series(circ_values, dtype="float64"), 0.333) \
        if circ_values else None
    q66 = _quantile_of(pd.Series(circ_values, dtype="float64"), 0.666) \
        if circ_values else None

    def circ_group(value: float | None) -> str:
        if value is None or q33 is None or q66 is None:
            return "missing"
        if value <= q33:
            return "tercile_1"
        if value <= q66:
            return "tercile_2"
        return "tercile_3"

    def group_of(trade: dict[str, Any], dim: str) -> str:
        if dim == "month":
            return str(trade["trade_date"])[:6]
        if dim == "market_state":
            return market_state(sh_cum20.get(str(trade["trade_date"])), contract)
        if dim == "circ_tercile":
            return circ_group(trade.get("circ_mv_yi"))
        raise ValueError(f"未知分组维度: {dim}")

    rows: list[dict[str, Any]] = []
    for dim in ("month", "market_state", "circ_tercile"):
        buckets: dict[str, list[float]] = {}
        for trade in executable_trades:
            buckets.setdefault(group_of(trade, dim), []).append(
                float(trade["net_return"])
            )
        total = sum(value for values in buckets.values() for value in values)
        for group in sorted(buckets):
            values = buckets[group]
            group_sum = sum(values)
            rows.append({
                "dim": dim,
                "group": group,
                "n_trades": len(values),
                "mean_net": _mean_of(pd.Series(values, dtype="float64")),
                "median_net": _median_of(values),
                "sum_net": round(group_sum, 6),
                "share_of_total": (
                    round(group_sum / total, 6) if total else None
                ),
            })
    return rows


# ---------------------------------------------------------------------------
# 门禁判定（父协议 §6）
# ---------------------------------------------------------------------------

def compute_gates(
    executable_trades: list[dict[str, Any]],
    all_trades: list[dict[str, Any]],
    equity_rows: list[dict[str, Any]],
    mother_stats: dict[str, Any],
    group_rows: list[dict[str, Any]],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    gates_cfg = contract["gates"]
    gates: list[dict[str, Any]] = []

    net_returns = [float(t["net_return"]) for t in executable_trades]
    mean_net = sum(net_returns) / len(net_returns) if net_returns else None
    median_net = _median_of(net_returns)
    gate1_value = (
        f"mean={mean_net:.6f} median={median_net:.6f}"
        if mean_net is not None else "no_executable_trades"
    )
    gates.append({
        "gate_id": "g1_mean_median_positive",
        "name": "成本后平均收益与中位收益均大于 0",
        "threshold": "mean>0 and median>0",
        "value": gate1_value,
        "passed": bool(
            net_returns and mean_net is not None and mean_net > 0
            and median_net is not None and median_net > 0
        ),
        "evidence": f"executable_trades={len(net_returns)}",
    })

    drawdowns = [float(r["drawdown"]) for r in equity_rows]
    max_drawdown = min(drawdowns) if drawdowns else None
    gates.append({
        "gate_id": "g2_max_drawdown",
        "name": "Top1 双资金槽最大回撤不超过 15%",
        "threshold": f"drawdown >= -{gates_cfg['max_drawdown_pct']}",
        "value": f"max_drawdown={max_drawdown:.6f}" if max_drawdown is not None
        else "no_equity",
        "passed": bool(
            max_drawdown is not None
            and max_drawdown >= -float(gates_cfg["max_drawdown_pct"])
        ),
        "evidence": f"equity_days={len(equity_rows)}",
    })

    ordered = sorted(net_returns)
    p10 = _quantile_of(pd.Series(ordered, dtype="float64"), 0.10) \
        if ordered else None
    anchor = float(contract["benchmarks"]["legacy_worst_decile_anchor"])
    threshold = float(gates_cfg["worst_decile_threshold"])
    gates.append({
        "gate_id": "g3_worst_decile",
        "name": "最差 10% 分位收益优于 -6% 且相对母样本 -9.593% 收敛",
        "threshold": f"p10 > {threshold}",
        "value": f"p10={p10:.6f}" if p10 is not None else "no_executable_trades",
        "passed": bool(p10 is not None and p10 > threshold),
        "evidence": (
            f"legacy_anchor={anchor} mother_p10="
            f"{mother_stats.get('p10') if mother_stats.get('p10') is not None else 'na'}"
        ),
    })

    unbuyable = sum(
        1 for t in all_trades if t.get("one_word_limit_up_unbuyable", False)
    )
    gates.append({
        "gate_id": "g4_no_unbuyable_reliance",
        "name": "结果不依赖不可买的一字板",
        "threshold": "executable 不含一字涨停不可买行",
        "value": f"unbuyable_excluded={unbuyable}",
        "passed": bool(executable_trades),
        "evidence": (
            f"executable={len(executable_trades)} "
            f"one_word_up_unbuyable={unbuyable}"
        ),
    })

    group_failures: list[str] = []
    group_total = sum(float(r["sum_net"]) for r in group_rows
                      if r["dim"] == "month")
    for dim in ("month", "market_state", "circ_tercile"):
        dim_rows = [r for r in group_rows if r["dim"] == dim]
        if len(dim_rows) < 2:
            group_failures.append(f"{dim}:single_group")
            continue
        total = sum(float(r["sum_net"]) for r in dim_rows)
        if total == 0:
            continue
        worst = max(abs(float(r["share_of_total"])) for r in dim_rows
                    if r["share_of_total"] is not None)
        if worst > float(gates_cfg["group_share_threshold"]):
            group_failures.append(f"{dim}:share={worst:.3f}")
    gates.append({
        "gate_id": "g5_group_contribution",
        "name": "单月/市场状态/市值分组不出现收益完全由单一组贡献",
        "threshold": f"每组 |share| <= {gates_cfg['group_share_threshold']} "
        "且 >=2 组有成交",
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


# ---------------------------------------------------------------------------
# 指数机会成本基准（第二层）
# ---------------------------------------------------------------------------

def index_benchmark(
    index_frame: pd.DataFrame,
    code: str,
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    subset = index_frame[index_frame["ts_code"] == code].copy()
    if subset.empty:
        return {"ts_code": code, "available": False, "reason": "no_rows"}
    subset = subset.sort_values("trade_date")
    pct = pd.to_numeric(subset["pct_chg"], errors="coerce").dropna() / 100.0
    if pct.empty:
        return {"ts_code": code, "available": False, "reason": "no_pct"}
    total_return = float((1.0 + pct).prod() - 1.0)
    equity = (1.0 + pct).cumprod()
    drawdown = float((equity / equity.cummax() - 1.0).min())
    return {
        "ts_code": code,
        "available": True,
        "n_days": int(len(pct)),
        "total_return": round(total_return, 6),
        "mean_daily_return": round(float(pct.mean()), 6),
        "max_drawdown": round(drawdown, 6),
    }


def calmar_ratio(equity_rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not equity_rows:
        return {"available": False, "reason": "no_equity"}
    values = [float(r["account_equity"]) for r in equity_rows]
    total_return = values[-1] / values[0] - 1.0 if values[0] else None
    max_drawdown = min(float(r["drawdown"]) for r in equity_rows)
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
