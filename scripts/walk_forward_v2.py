"""离线可测的 board_ladder v2 分层 walk-forward 计算模块（不连库、无 IO）。

设计依据：docs/WALK_FORWARD_V2_DESIGN.md（路线图 M5）、docs/BOARD_LADDER_V2_DESIGN.md
与 schemas/walk_forward_v2.json。候选基线为 v2 三层连板池（99cc8b8）：每层独立
eligible 与 is_top2 中性截断（amount_yi 降序 + ts_code 升序，每日每层 ≤2）。
执行层沿用 v1.2/v1.4 冻结参数（市场状态空仓、止损/熔断/双槽/成本、d1_open 代理）。
主口径 = 中性基线（每层主账户）；L1 H3 / L2 H4 为预登记描述性对照线（只输出、
不判门禁）。共享 v1/v1.2 模块撮合/熔断/基准函数，只读引用，不修改冻结件。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from runtime import PROJECT_ROOT
from walk_forward import (
    _mean_of,
    _median_of,
    calmar_ratio,
    group_performance,
    hash_series,
    index_benchmark,
    market_state,
)
from walk_forward_v1_2 import simulate_main_account


CONTRACT_PATH = PROJECT_ROOT / "schemas" / "walk_forward_v2.json"

LAYERS = ("L1", "L2", "L3")

# 预登记对照线（先于执行写入契约与设计，不在结果中事后挑线）：
# line -> (适用层, 条件说明)。h3/h4 均未过 robust A 级（M4），只作描述性对照。
LINE_LAYERS = {
    "baseline": None,
    "h3": "L1",
    "h4": "L2",
}


def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        contract = json.load(stream)
    if contract.get("schema_version") != 1:
        raise RuntimeError("walk_forward v2 契约版本不是 1")
    return contract


def v2_mother_map(eligible: pd.DataFrame,
                  contract: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """母样本净收益：由 v2 冻结 CSV 的 d1_gap_pct/d1_pct_chg 合成（三层同口径）。

    口径与 theme_joint_diagnosis v1 一致：D+1 竞价买入（d1_gap_pct 高开）→
    D+1 收盘卖出（d1_pct_chg），扣 20bp。纯 CSV 复现，不依赖数据库。
    """
    cost = float(contract["execution"]["cost_bps"]) / 10000.0
    gap = pd.to_numeric(eligible["d1_gap_pct"], errors="coerce")
    chg = pd.to_numeric(eligible["d1_pct_chg"], errors="coerce")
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


def line_candidates(cands: pd.DataFrame, line: str,
                    layer: str | None = None) -> pd.DataFrame:
    """对照线候选：层内 eligible 且 is_top2 且满足线条件（baseline 无条件）。

    返回帧保留 v2 候选全部列；`h3_eligible`/`h4_eligible` 标志仅对 eligible 且
    top2 行有值（theme_missing_split 语义：无题材数据视为不满足）。
    """
    eligible = cands[~cands["excluded"]].copy()
    if layer is not None:
        eligible = eligible[eligible["layer"] == layer]
    top2 = eligible[eligible["is_top2"]].copy()
    top2["h3_eligible"] = top2["max_is_top3_u_member"].eq(True)
    top2["h4_eligible"] = top2["height_gap"].ge(0.0) & top2["height_gap"].le(2.0)
    if line == "h3":
        return top2[top2["h3_eligible"]].reset_index(drop=True)
    if line == "h4":
        return top2[top2["h4_eligible"]].reset_index(drop=True)
    return top2.reset_index(drop=True)


def rank_line_candidates(frame: pd.DataFrame) -> pd.DataFrame:
    """线内每日重排：amount_yi 降序 + ts_code 升序，rank_in_day=1..k、is_top2=True。

    基线层直接使用 v2 构建器产出的层内 rank_in_day/is_top2（无需重排）；
    对照线在过滤后需要在线内重排，主账户取线内每日第一名。
    """
    if frame.empty:
        return frame
    out = frame.copy()
    out["is_top2"] = True
    out["rank_in_day"] = out.groupby("trade_date")["amount_yi"].rank(
        method="first", ascending=False
    ).astype(int)
    # 同名次并列按 ts_code 升序稳定化（与 v2 构建器口径一致）
    out = out.sort_values(
        ["trade_date", "amount_yi", "ts_code"],
        ascending=[True, False, True],
    ).reset_index(drop=True)
    out["rank_in_day"] = out.groupby("trade_date").cumcount() + 1
    return out


def simulate_line(
    cands: pd.DataFrame,
    line: str,
    day_map: Mapping[tuple[str, str], Mapping[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    sh_cum20: Mapping[str, float | None],
    layer: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """单线主账户回放：候选 = 线内每日第一名，双槽撮合（复用 v1.2 引擎）。

    返回 (trades, equity)，行内注入 layer/line/h3_hit/h4_hit 标记列。
    """
    line_cands = line_candidates(cands, line, layer=layer)
    line_cands = rank_line_candidates(line_cands)
    if line_cands.empty:
        return [], []
    trades, equity = simulate_main_account(
        line_cands, day_map, calendar, contract, sh_cum20=sh_cum20,
    )
    effective_layer = layer if layer is not None else (LINE_LAYERS[line] or "")
    for trade in trades:
        trade["layer"] = effective_layer
        trade["line"] = line
        trade["h3_hit"] = bool(
            trade.get("ts_code")
            and trade.get("trade_date")
            and _hit_flag(line_cands, trade, "h3_eligible")
        )
        trade["h4_hit"] = bool(
            trade.get("ts_code")
            and trade.get("trade_date")
            and _hit_flag(line_cands, trade, "h4_eligible")
        )
    for row in equity:
        row["layer"] = effective_layer
        row["line"] = line
    return trades, equity


def _hit_flag(frame: pd.DataFrame, trade: Mapping[str, Any],
              column: str) -> bool:
    if frame.empty:
        return False
    match = frame[
        (frame["trade_date"] == str(trade["trade_date"]))
        & (frame["ts_code"] == str(trade["ts_code"]))
    ]
    if match.empty:
        return False
    return bool(match.iloc[0][column])


def rolling_windows(
    cands: pd.DataFrame,
    eligible: pd.DataFrame,
    mother: Mapping[tuple[str, str], dict[str, Any]],
    trades: list[dict[str, Any]],
    calendar: list[str],
    contract: Mapping[str, Any],
    layer: str,
) -> list[dict[str, Any]]:
    """v2 分层滚动窗口（60/20）：母样本/中性 top2 净收益 + 截断键相关性 + 空仓作用面。"""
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
    win_elig_all = eligible[eligible["layer"] == layer]
    for window_id, start in enumerate(
            range(0, len(calendar) - length + 1, step)):
        end = start + length
        days = set(calendar[start:end])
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


def _safe_spearman(x: pd.Series, y: pd.Series) -> float | None:
    xx = pd.to_numeric(x, errors="coerce")
    yy = pd.to_numeric(y, errors="coerce")
    mask = xx.notna() & yy.notna()
    xx, yy = xx[mask], yy[mask]
    if len(xx) < 3 or xx.nunique() < 2 or yy.nunique() < 2:
        return None
    value = xx.rank().corr(yy.rank())
    return None if value is None or math.isnan(value) else round(value, 6)


def compute_gates_v2(
    executable_trades: list[dict[str, Any]],
    all_trades: list[dict[str, Any]],
    equity_rows: list[dict[str, Any]],
    mother_stats: dict[str, Any],
    group_rows: list[dict[str, Any]],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """g1–g6 判定（同 v1.4 逻辑，去掉 legacy_worst_decile_anchor 引用）。"""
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
        "name": "主账户双资金槽最大回撤不超过 15%",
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
    threshold = float(gates_cfg["worst_decile_threshold"])
    gates.append({
        "gate_id": "g3_worst_decile",
        "name": "最差 10% 分位收益优于 -6% 且相对母样本收敛",
        "threshold": f"p10 > {threshold}",
        "value": f"p10={p10:.6f}" if p10 is not None else "no_executable_trades",
        "passed": bool(p10 is not None and p10 > threshold),
        "evidence": (
            f"mother_p10="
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
        "evidence": "group_total_net=" + (
            f"{sum(float(r['sum_net']) for r in group_rows if r['dim'] == 'month'):.6f}"
            if any(r["dim"] == "month" for r in group_rows) else "na"
        ),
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


def _quantile_of(series: pd.Series, quantile: float) -> float | None:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return None
    return round(float(values.quantile(quantile)), 6)


def hypothesis_lines_stats(
    trades_by_line: Mapping[str, list[dict[str, Any]]],
    equity_by_line: Mapping[str, list[dict[str, Any]]],
    contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """对照线描述性统计（每层 × 线）：成交/净值/回撤，不判门禁。"""
    min_executable = int(contract["gates"]["min_executable_trades"])
    rows: list[dict[str, Any]] = []
    for line in ("baseline", "h3", "h4"):
        trades = trades_by_line.get(line, [])
        equity = equity_by_line.get(line, [])
        layer = LINE_LAYERS[line] or ""
        executable = [t for t in trades if t["executable"]]
        net = [float(t["net_return"]) for t in executable]
        mean = sum(net) / len(net) if net else None
        drawdowns = [float(r["drawdown"]) for r in equity]
        max_dd = min(drawdowns) if drawdowns else None
        final_equity = (
            float(equity[-1]["account_equity"]) if equity else None
        )
        note = ""
        if line in ("h3", "h4"):
            note = (
                f"描述性对照线（M4 未过 robust A 级，不判门禁）；"
                f"min_executable={min_executable}"
            )
            if len(executable) < min_executable:
                note += "；成交不足 30 笔仅描述"
        rows.append({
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
        })
    return rows
