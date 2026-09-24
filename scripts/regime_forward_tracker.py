"""前向 regime 分桶样本追踪器（只读本地文件，0 连库）。

目标（勿迷失）：regime_split_precheck 已给出样本内证据，但制度开关/仓位层不能在
样本内兑现。本工具只追踪前向三线（M6 v2 / S2-6 A线 / S2-7 BC1）的实际记录，
按 daily_log.market_state 分 up/range/down 累计：
  - 前向交易日数（段日数，对应 e6 的 >=40 判定）
  - 信号日数（线内有信号/并行记账的天数）
  - filled=1 的可成交笔数与已回填净收益笔数
  - 已成交净收益的 mean / PF / 盈亏比 / 等权回撤

口径：
  - regime 取 daily_log 的 `market_state` 原值（up/range/down），不重算指数。
  - 只统计各线正式前向起点后的非预览日；成交行须命中对应冻结判定线信号键。
  - M6 交易表日期列 = `signal_date`；S2-6/S2-7 = `trade_date`。
  - 收益主口径 = `net_return`（T+1 开盘卖，20bp）；S2-6 的 V1(2%) `cond_*`
    不并入主口径（仍为并行记账研究线）。
  - 等权回撤 = 已成交净收益按交易日期排序累加的最大回撤。
  - 0 连库、0 写库；可选输出本地 JSON（0600）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from s2_5_gated_precheck import _stats  # noqa: E402
from regime_history_audit import (  # noqa: E402
    ma250_filtered_regime,
    ma250_regime,
)
from regime_split_precheck import ma60_regime  # noqa: E402

STATES = ("up", "range", "down")
M6_ROOT = PROJECT_ROOT / "m6"
S26_ROOT = PROJECT_ROOT / "s26"
S27_ROOT = PROJECT_ROOT / "s27"

INDEX_HISTORY_DEFAULT = PROJECT_ROOT / "reports" / "index_regime_tags.csv"

LINE_SPECS = {
    "m6": {
        "label": "M6 v2",
        "root": M6_ROOT,
        "trade_date_col": "signal_date",
        "forward_start": "20260817",
        "signal_selector": "m6_v2",
    },
    "s26": {
        "label": "S2-6 A线(a1)",
        "root": S26_ROOT,
        "trade_date_col": "trade_date",
        "forward_start": "20260814",
        "signal_selector": "s26_a1",
    },
    "s27": {
        "label": "S2-7 BC1",
        "root": S27_ROOT,
        "trade_date_col": "trade_date",
        "forward_start": "20260814",
        "signal_selector": "s27_bc1",
    },
}


def read_local_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    try:
        result = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return result


def _is_one(value: Any) -> bool:
    return str(value).strip() in {"1", "1.0", "True", "true"}


def _truthy(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.lower().isin(
        {"1", "1.0", "true", "yes"}
    )


def _load_signal_history(root: Path) -> pd.DataFrame:
    frames = [
        pd.read_csv(path, dtype=str, keep_default_na=False)
        for path in sorted((root / "signals").glob("T_*.csv"))
    ]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _selected_signal_mask(
    signals: pd.DataFrame, selector: str,
) -> pd.Series:
    if selector == "m6_v2":
        return (
            (~_truthy(signals["excluded"]))
            & _truthy(signals["theme_leader"])
            & (~_truthy(signals["overheat"]))
            & (~_truthy(signals["market_state_up"]))
            & _truthy(signals["is_sel_f4"])
            & signals["layer"].astype(str).eq("L1")
        )
    line_column = {"s26_a1": "is_a1", "s27_bc1": "is_bc1"}[selector]
    return (
        (~_truthy(signals["excluded"]))
        & _truthy(signals[line_column])
        & (~_truthy(signals["one_word_t_open"]))
    )


def _scope_forward_records(
    spec: Mapping[str, Any], logs: pd.DataFrame, trades: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Keep only formal forward days and the configured line's trade keys.

    Legacy fixtures or exports without signal provenance retain their previous
    behavior. Production signal histories provide the preview flag and frozen
    line markers needed to exclude preview days, pre-forward history and rows
    from other strategy definitions.
    """
    selector = spec.get("signal_selector")
    forward_start = spec.get("forward_start")
    if not selector or not forward_start:
        return logs, trades

    signals = _load_signal_history(spec["root"])
    base_required = {"trade_date", "ts_code", "preview", "excluded"}
    selector_required = {
        "m6_v2": {
            "theme_leader", "overheat", "market_state_up", "is_sel_f4", "layer",
        },
        "s26_a1": {"is_a1", "one_word_t_open"},
        "s27_bc1": {"is_bc1", "one_word_t_open"},
    }[selector]
    if signals.empty or not (base_required | selector_required).issubset(
        signals.columns
    ):
        return logs, trades

    signal_dates = signals["trade_date"].astype(str).str.strip()
    formal = (
        (~_truthy(signals["preview"]))
        & signal_dates.ge(forward_start)
    )
    formal_signals = signals.loc[formal].copy()
    preview = _truthy(signals["preview"])
    preview_dates = (
        set(signal_dates[preview]) - set(signal_dates[~preview])
    )

    scoped_logs = logs.copy()
    if not scoped_logs.empty:
        log_dates = scoped_logs["trade_date"].astype(str).str.strip()
        log_formal = (
            log_dates.ge(forward_start)
            & (~log_dates.isin(preview_dates))
        )
        if "notes" in scoped_logs.columns:
            preview_note = scoped_logs["notes"].astype(str).str.contains(
                "预览|preview", case=False, regex=True, na=False
            )
            log_formal &= ~preview_note
        scoped_logs = scoped_logs.loc[log_formal].copy()

    if trades.empty:
        return scoped_logs, trades
    selected = _selected_signal_mask(
        formal_signals, selector
    )
    keys = set(zip(
        formal_signals.loc[selected, "trade_date"].astype(str),
        formal_signals.loc[selected, "ts_code"].astype(str),
    ))
    date_col = spec["trade_date_col"]
    keep = [
        (str(day), str(code)) in keys
        for day, code in zip(trades[date_col], trades["ts_code"])
    ]
    return scoped_logs, trades.loc[keep].copy()


def realized_stats(nets: list[float]) -> dict[str, Any]:
    series = pd.Series(nets, dtype="float64").dropna()
    stats = _stats(series)
    equity = pd.Series([0.0] + series.tolist(), dtype="float64").cumsum()
    stats["max_drawdown"] = (equity - equity.cummax()).min()
    return stats


READINESS_THRESHOLDS = {
    "minimum_regime_days": 40,
    "minimum_exits": 30,
    "minimum_mean": 0.0,
    "minimum_profit_factor": 1.0,
    "minimum_max_drawdown": -0.20,
}

def readiness_for_bucket(days: int, stats: Mapping[str, Any]) -> dict[str, Any]:
    """Return an explicit, machine-readable parameter-change gate."""
    checks = {
        "regime_days": bool(days >= READINESS_THRESHOLDS["minimum_regime_days"]),
        "exits": bool(int(stats.get("n", 0) or 0) >= READINESS_THRESHOLDS["minimum_exits"]),
        "mean": bool(stats.get("mean") is not None
                     and stats.get("mean") > READINESS_THRESHOLDS["minimum_mean"]),
        "profit_factor": bool(stats.get("profit_factor") is not None
                              and stats.get("profit_factor") >= READINESS_THRESHOLDS["minimum_profit_factor"]),
        "max_drawdown": bool(stats.get("max_drawdown") is not None
                             and stats.get("max_drawdown") >= READINESS_THRESHOLDS["minimum_max_drawdown"]),
    }
    sample_ready = checks["regime_days"] and checks["exits"]
    eligible = all(checks.values())
    status = "eligible" if eligible else (
        "performance_rejected" if sample_ready else "insufficient_sample"
    )
    return {
        "eligible_for_parameter_change": eligible,
        "status": status,
        "checks": checks,
        "thresholds": dict(READINESS_THRESHOLDS),
    }



def regime_of(logs: pd.DataFrame, date: Any) -> str:
    if logs.empty:
        return "unknown"
    match = logs[logs["trade_date"] == str(date).strip()]
    if match.empty:
        return "unknown"
    state = str(match.iloc[0].get("market_state", "")).strip()
    return state if state in STATES else "unknown"


def load_index_tags(path: Path) -> dict[str, Any] | None:
    if path is None or not path.exists():
        return None
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    if frame.empty or "trade_date" not in frame.columns:
        return None
    frame["trade_date"] = frame["trade_date"].astype(str)
    dates = frame["trade_date"].tolist()
    close = dict(zip(
        frame["trade_date"],
        pd.to_numeric(frame["close"], errors="coerce"),
    ))

    def tag_column(name: str, builder):
        if name in frame.columns:
            values = frame[[name]].copy()
            values[name] = values[name].astype(str)
            return dict(zip(frame["trade_date"], values[name]))
        return builder(close, dates)

    return {
        "dates": dates,
        "ma60": tag_column("ma60", ma60_regime),
        "ma250": tag_column("ma250", ma250_regime),
        "ma250_filtered": tag_column(
            "ma250_filtered", ma250_filtered_regime
        ),
    }


def _macro_counts(
    spec: Mapping[str, Any],
    tag_name: str,
    tags: Mapping[str, Any],
) -> dict[str, Any]:
    root: Path = spec["root"]
    logs = read_local_csv(root / "daily_log.csv")
    trades = read_local_csv(root / "trades.csv")
    logs, trades = _scope_forward_records(spec, logs, trades)
    date_col = spec["trade_date_col"]
    state_map = tags[tag_name]

    counts = {"up": 0, "range": 0, "down": 0, "unknown": 0}
    for day in logs["trade_date"].astype(str).unique():
        state = state_map.get(day, "unknown")
        counts[state] = counts.get(state, 0) + 1

    filled_counts = {"up": 0, "range": 0, "down": 0, "unknown": 0}
    nets: dict[str, list[float]] = {
        "up": [], "range": [], "down": [], "unknown": []
    }
    if not trades.empty:
        for row in trades.itertuples(index=False):
            day = str(getattr(row, date_col))
            state = state_map.get(day, "unknown")
            if not _is_one(getattr(row, "filled", "")):
                continue
            filled_counts[state] += 1
            value = _to_float(getattr(row, "net_return", None))
            if value is not None:
                nets[state].append(value)
    return {
        "days": counts,
        "filled": filled_counts,
        "exited": {state: len(nets[state]) for state in nets},
        "stats": {state: realized_stats(nets[state]) for state in nets},
    }


def print_macro_summary(
    specs: Mapping[str, Any],
    tags: Mapping[str, Any] | None,
) -> None:
    print("\n=== 宏观标签（ma60 / ma250_filtered，仅观察） ===\n")
    if tags is None:
        print("  未找到 index_history，无法显示宏观标签；先跑 regime_history_audit --dump-tags。\n")
        return
    for tag_name in ("ma60", "ma250_filtered"):
        print(f"--- {tag_name} ---")
        for key, spec in specs.items():
            counts = _macro_counts(spec, tag_name, tags)
            print(f"  {spec['label']:<18} 日数 " + "  ".join(
                f"{state}={counts['days'][state]}" for state in ("up", "range", "down")
            ))
            for state in ("up", "range", "down"):
                stats = counts["stats"][state]
                n = stats.get("n", 0)
                e5 = n >= 30
                e6 = counts["days"][state] >= 40
                verdict = "样本不足/观察中" if (not e5 or not e6) else "样本足待读收益"
                print(
                    f"    {state:<6} filled={counts['filled'][state]:>3} "
                    f"已退出={counts['exited'][state]:>3} "
                    f"mean={_fmt(stats.get('mean'), '{:+.2%}')} "
                    f"PF={_fmt(stats.get('profit_factor'), '{:.2f}')} "
                    f"回撤={_fmt(stats.get('max_drawdown'), '{:.1%}')} "
                    f"[e5:{'✓' if e5 else '✗'} e6:{'✓' if e6 else '✗'}] {verdict}"
                )
        print()


def progress_for_line(spec: Mapping[str, Any]) -> dict[str, Any]:
    root: Path = spec["root"]
    logs = read_local_csv(root / "daily_log.csv")
    trades = read_local_csv(root / "trades.csv")
    logs, trades = _scope_forward_records(spec, logs, trades)
    date_col = spec["trade_date_col"]

    output: dict[str, Any] = {
        "line": spec["label"],
        "logged_days": 0,
        "regime_days": {state: 0 for state in STATES},
        "regime_trades": {state: 0 for state in STATES},
        "regime_filled": {state: 0 for state in STATES},
        "regime_stats": {},
        "regime_exited": {state: 0 for state in STATES},
        "readiness": {
            state: readiness_for_bucket(0, {"n": 0}) for state in STATES
        },
    }

    if logs.empty:
        return output

    logs = logs.copy()
    output["logged_days"] = int(logs["trade_date"].nunique())
    for date in logs["trade_date"].unique():
        state = regime_of(logs, date)
        if state in STATES:
            output["regime_days"][state] += 1

    if trades.empty:
        return output

    trades = trades.copy()
    trades["_regime"] = trades[date_col].map(
        lambda date: regime_of(logs, date)
    )
    for state in STATES:
        rows = trades[trades["_regime"] == state]
        output["regime_trades"][state] = int(len(rows))
        filled = rows[rows.get("filled", pd.Series([""] * len(rows))).map(_is_one)]
        output["regime_filled"][state] = int(len(filled))
        nets: list[float] = []
        for value in filled.get("net_return", pd.Series([""] * len(filled))):
            parsed = _to_float(value)
            if parsed is not None:
                nets.append(parsed)
        output["regime_exited"][state] = len(nets)
        output["regime_stats"][state] = realized_stats(nets)
        output["readiness"][state] = readiness_for_bucket(
            output["regime_days"][state], output["regime_stats"][state],
        )
    return output


def _fmt(value: Any, template: str) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    return template.format(value)


def print_progress(specs: Mapping[str, Any]) -> None:
    results = {key: progress_for_line(spec) for key, spec in specs.items()}
    print("前向 regime 分桶样本追踪（只读本地文件，0 连库）")
    print("口径：regime=daily_log.market_state；收益=T+1开盘卖 net_return；"
          "e6=段日数>=40；e5=n>=30\n")
    for key, spec in specs.items():
        result = results[key]
        print(f"== {result['line']} ==")
        print(f"  记录交易日 {result['logged_days']} / "
              + "  ".join(
                  f"{state}={result['regime_days'][state]}"
                  for state in STATES
              ))
        for state in STATES:
            stats = result["regime_stats"].get(state, {"n": 0})
            n = stats.get("n", 0)
            e5 = n >= 30
            e6 = result["regime_days"][state] >= 40
            gate = "样本不足/观察中" if (not e5 or not e6) else (
                "已满足样本门" if stats.get("mean", 0) > 0 else "样本足但待读收益"
            )
            print(
                f"  {state:<6} 日数={result['regime_days'][state]:>3} "
                f"交易行={result['regime_trades'][state]:>3} "
                f"filled={result['regime_filled'][state]:>3} "
                f"已退出={result['regime_exited'][state]:>3} "
                f"mean={_fmt(stats.get('mean'), '{:+.2%}')} "
                f"PF={_fmt(stats.get('profit_factor'), '{:.2f}')} "
                f"盈亏比={_fmt(stats.get('payoff_ratio'), '{:.2f}')} "
                f"回撤={_fmt(stats.get('max_drawdown'), '{:.1%}')} "
                f"[e5:{'✓' if e5 else '✗'} e6:{'✓' if e6 else '✗'}] "
                f"{gate}"
            )
        print()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--index-history",
        type=Path,
        default=INDEX_HISTORY_DEFAULT,
    )
    args = parser.parse_args()

    specs = {
        key: spec
        for key, spec in LINE_SPECS.items()
    }
    results = print_progress(specs)
    tags = load_index_tags(args.index_history)
    print_macro_summary(specs, tags)

    if args.output:
        payload = {
            "lines": {
                key: {
                    "label": results[key]["line"],
                    "logged_days": results[key]["logged_days"],
                    "regime_days": results[key]["regime_days"],
                    "regime_trades": results[key]["regime_trades"],
                    "regime_filled": results[key]["regime_filled"],
                    "regime_exited": results[key]["regime_exited"],
                    "readiness": results[key]["readiness"],
                    "regime_stats": {
                        state: {
                            k: (None if pd.isna(v) else v)
                            for k, v in stats.items()
                        }
                        for state, stats in results[key]["regime_stats"].items()
                    },
                }
                for key in specs
            }
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        os.chmod(args.output, 0o600)
        print(f"追踪 JSON 已写：{args.output}")


if __name__ == "__main__":
    main()
