"""只读生成 walk-forward S2-3 选择层升级报告本地研究资产。

设计依据：docs/WALK_FORWARD_S2_3_DESIGN.md、scripts/s2_selection_precheck.py
（Q2 换手高为唯一正向选择层特征）与 schemas/walk_forward_s2_3.json。本工具没有
--apply，不写数据库，不接入 run_daily.py；只向 reports/ 写本地研究 CSV。输入为
v2 候选构建器冻结产物（99cc8b8，manifest SHA-256 430742fc...b5279）+ daily_price/
index_daily 只读 SQL。

判定基线 main = M6 v2 判定线复现（L1 题材领涨 + 首封早<=冻结中位 111039.0，
T+1 开盘卖）+ 弹性门禁 e1-e6；选择层升级 = 在基线上叠加 Q2 换手高（q2 当日合格行
中位以上 / q2_top40 前40%，冻结候选 CSV 特征，无需数据库）；no_overheat /
t1_close_exit 为描述性对照线。收益用对称 adj（U13 强制）。要求工作树干净并绑定
冻结提交与脚本/契约哈希。L2/L3 已否定，本引擎 L1 专属；反转翻倍线另行 S2-4。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from limit_list_d_publication import (
    engine_for_database,
    require_read_only,
    sha256,
    validate_database_name,
)
from run_walk_forward_v3_dry_run import (
    day_price_map,
    hash_series,
    load_calendar,
    load_candidates,
    load_day_prices,
    load_index_daily,
    sh_cum20_map,
    to_float,
    write_csv_gz,
)
from runtime import PROJECT_ROOT
from walk_forward import (
    group_performance,
    has_prices,
    market_state,
    next_n_days,
    one_word_limit_up,
    unresolved_corporate_action,
)
from walk_forward_s2_3 import (
    ALL_LINES,
    CONTRACT_PATH,
    GATE_LINES,
    LAYERS,
    SKIP_REASON_MARKET_STATE,
    apply_overheat_filter,
    apply_selection,
    compute_gates_elastic,
    elastic_stats,
    add_selection_features,
    hypothesis_lines_stats_s2_3,
    line_candidates,
    load_contract,
    mark_selection,
    s2_mother_map,
    simulate_s2_account,
)


SCRIPT_PATH = Path(__file__).resolve()
CORE_PATH = PROJECT_ROOT / "scripts" / "walk_forward_s2_3.py"
CANDIDATES_DEFAULT = (
    "reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
)
INDEX_CODES = ("000001.SH", "399001.SZ", "399006.SZ")


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=PROJECT_ROOT, check=True,
        capture_output=True, text=True,
    ).stdout.strip())
    return commit, dirty


def read_manifest(run_dir: Path) -> dict[str, Any]:
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"研究层运行目录缺少 manifest.json: {run_dir}")
    with manifest_path.open(encoding="utf-8") as stream:
        manifest = json.load(stream)
    if manifest.get("status") != "complete":
        raise RuntimeError(f"研究层产物非 complete 状态: {run_dir}")
    return manifest


def check_input_dir(name: str, value: str) -> tuple[Path, dict[str, Any]]:
    run_dir = (PROJECT_ROOT / value).resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if run_dir.parent != reports_root or not run_dir.is_dir():
        raise RuntimeError(f"{name} 必须是 reports/ 下的直接子目录: {value}")
    return run_dir, read_manifest(run_dir)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    result = (ordered[middle] if len(ordered) % 2
              else (ordered[middle - 1] + ordered[middle]) / 2.0)
    return round(result, 6)


# ---------------------------------------------------------------------------
# 候选加载与规范化
# ---------------------------------------------------------------------------

def load_theme_leaders(candidates_dir: Path, start_date: str,
                       end_date: str) -> pd.DataFrame:
    """S2-3 池 = 冻结候选 L1 题材领涨行；Q2 特征在全量合格行上按日计算。

    Q2 分位口径与 S2 选择层预检一致：to_med/to_pct 基于区间内全部冻结候选
    合格行（excluded=False，全层），再筛 L1 题材领涨池，保证特征可分位复现。
    """
    cands = load_candidates(candidates_dir / "candidates.csv.gz")
    cands = cands[
        (cands["trade_date"] >= start_date)
        & (cands["trade_date"] <= end_date)
    ].copy()
    cands = add_selection_features(cands)
    pool = cands[
        (cands["layer"] == "L1")
        & (cands["theme_leader"] == True)  # noqa: E712
    ].reset_index(drop=True)
    return pool


# ---------------------------------------------------------------------------
# 池走查
# ---------------------------------------------------------------------------

def build_pool_survey(
    pool: pd.DataFrame,
    day_map: dict[tuple[str, str], dict[str, Any]],
    calendar: list[str],
    mother: dict[tuple[str, str], dict[str, Any]],
    contract: dict[str, Any],
    cum20_by_date: dict[str, float | None] | None = None,
) -> pd.DataFrame:
    """题材领涨候选走查：价格决策标志 + 市场状态 + 母样本净收益。"""
    params = contract["execution"]
    tolerance = float(params["one_word_tolerance"])
    continuity = float(params["corporate_action_continuity_tolerance"])
    skip_states = set(params.get("market_state_skip") or [])
    date_index = {date: index for index, date in enumerate(calendar)}
    cum20_by_date = cum20_by_date or {}
    rows: list[dict[str, Any]] = []
    for row in pool.itertuples(index=False):
        key = (row.trade_date, row.ts_code)
        t = day_map.get(key)
        d1_date = next_n_days(calendar, date_index, str(row.trade_date), 1)
        d1 = day_map.get((d1_date, row.ts_code)) if d1_date else None
        no_up_limit = t is None or t.get("up_limit") is None
        one_word = bool(
            t is not None and one_word_limit_up(t, tolerance)
        )
        no_t1_trading_day = d1_date is None
        no_t1_price = bool(
            d1_date is not None
            and (d1 is None or not has_prices(d1))
        )
        ca = bool(
            t is not None and d1 is not None
            and unresolved_corporate_action(t, d1, continuity)
        )
        eligible = row.excluded == False  # noqa: E712
        eligible_final = eligible and not row.filter_overheat
        market_state_value = ""
        market_state_skip = False
        if eligible:
            cum20 = cum20_by_date.get(str(row.trade_date))
            market_state_value = market_state(cum20, contract)
            market_state_skip = market_state_value in skip_states
        mother_record = mother.get(key, {})
        adj_symmetric_raw = bool(
            mother_record.get("adj_symmetric_raw")
            if not no_up_limit and not no_t1_trading_day and not no_t1_price
            and not ca else False
        )
        rows.append({
            "layer": row.layer,
            "trade_date": row.trade_date,
            "ts_code": row.ts_code,
            "name": row.name,
            "board_streak": row.board_streak,
            "primary_source": row.primary_source,
            "event_conflict": row.event_conflict,
            "source_gap": row.source_gap,
            "ll_first_time": row.ll_first_time,
            "ll_open_times": row.ll_open_times,
            "limit_amount_ratio": row.limit_amount_ratio,
            "amount_yi": row.amount_yi,
            "vol_ratio": row.vol_ratio,
            "circ_mv_yi": row.circ_mv_yi,
            "turnover_rate": row.turnover_rate,
            "prev_first_board_count": row.prev_first_board_count,
            "broken_rate": row.broken_rate,
            "max_board_height": row.max_board_height,
            "promotion_rate": row.promotion_rate,
            "sh_index_pct": row.sh_index_pct,
            "market_amount_yi": row.market_amount_yi,
            "u_concept_count": row.u_concept_count,
            "broad_u_concept_count": row.broad_u_concept_count,
            "max_u_member_count": row.max_u_member_count,
            "max_u_market_share": row.max_u_market_share,
            "max_is_top3_u_member": row.max_is_top3_u_member,
            "theme_diffusion_ge3": row.theme_diffusion_ge3,
            "height_gap": row.height_gap,
            "d1_gap_pct": row.d1_gap_pct,
            "d1_pct_chg": row.d1_pct_chg,
            "missing_reason": row.missing_reason,
            "exclude_reasons": row.exclude_reasons,
            "excluded": row.excluded,
            "rank_in_day": row.rank_in_day,
            "is_top2": row.is_top2,
            "q2": bool(row.q2),
            "q2_top40": bool(row.q2_top40),
            "filter_overheat": row.filter_overheat,
            "eligible_final": eligible_final,
            "market_state": market_state_value,
            "market_state_skip": market_state_skip,
            "no_up_limit": no_up_limit,
            "one_word_limit_up_unbuyable": one_word,
            "no_t1_trading_day": no_t1_trading_day,
            "no_t1_price": no_t1_price,
            "corporate_action_unresolved": ca,
            "adj_symmetric_raw": adj_symmetric_raw,
            "has_entry": bool(
                eligible_final
                and not market_state_skip
                and not no_up_limit
                and not one_word
                and not no_t1_trading_day
                and not no_t1_price
                and not ca
            ),
            "mother_net_return": mother_record.get("mother_net_return"),
        })
    return pd.DataFrame(rows)


def build_survey_summary(
    survey: pd.DataFrame,
    mother: dict[tuple[str, str], dict[str, Any]],
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for layer in LAYERS:
        layer_survey = survey[survey["layer"] == layer]
        for date in sorted(layer_survey["trade_date"].unique()):
            day = layer_survey[layer_survey["trade_date"] == date]
            rows.append({
                "layer": layer,
                "summary_type": "day",
                "summary_key": date,
                "value": (
                    f"leader={int(len(day))};"
                    f"eligible={int((~day['excluded']).sum())};"
                    f"overheat={int(day['filter_overheat'].sum())};"
                    f"mother={int(day['mother_net_return'].notna().sum())}"
                ),
            })
        for month in sorted(layer_survey["trade_date"].str[:6].unique()):
            month_survey = layer_survey[
                layer_survey["trade_date"].str[:6] == month
            ]
            mother_values = [
                float(value) for value in month_survey["mother_net_return"]
                if value is not None and pd.notna(value)
            ]
            rows.append({
                "layer": layer,
                "summary_type": "month",
                "summary_key": month,
                "value": (
                    f"leader={int(len(month_survey))};"
                    f"mother={len(mother_values)};"
                    f"mean={_mean(mother_values) if mother_values else 'na'};"
                    f"median={_median(mother_values) if mother_values else 'na'}"
                ),
            })
        skip_counts = {
            "no_up_limit": int(layer_survey["no_up_limit"].sum()),
            "one_word_limit_up_unbuyable": int(
                layer_survey["one_word_limit_up_unbuyable"].sum()
            ),
            "no_t1_trading_day": int(layer_survey["no_t1_trading_day"].sum()),
            "no_t1_price": int(layer_survey["no_t1_price"].sum()),
            "corporate_action_unresolved": int(
                layer_survey["corporate_action_unresolved"].sum()
            ),
            "market_state_skip": int(layer_survey["market_state_skip"].sum()),
            "adj_symmetric_raw": int(layer_survey["adj_symmetric_raw"].sum()),
        }
        for key, count in skip_counts.items():
            rows.append({
                "layer": layer,
                "summary_type": "skip",
                "summary_key": key,
                "value": str(int(count)),
            })
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="只读生成 walk-forward S2 打板时点报告（题材领涨 + T 日 up_limit "
                    "买入 → T+1 卖 + v1.2 执行纪律 + 弹性门禁）；没有写库入口"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--candidates-dir", default=CANDIDATES_DEFAULT)
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    commit, dirty = git_state()
    if dirty:
        raise RuntimeError("工作树不干净，拒绝生成不可复现的 walk-forward S2 报告")
    contract = load_contract()
    candidates_dir, candidates_manifest = check_input_dir(
        "candidates-dir", args.candidates_dir
    )
    candidates_sha = sha256(candidates_dir / "manifest.json")
    binding = contract["frozen_binding"]
    if candidates_sha != binding["candidates_manifest_sha256"]:
        raise RuntimeError(
            "候选构建器产物 manifest SHA-256 与冻结契约不一致: "
            f"{candidates_sha}"
        )
    frozen_commit = binding["candidate_builder_commit"]
    manifest_commit = candidates_manifest.get("git_commit")
    if manifest_commit and manifest_commit != frozen_commit:
        raise RuntimeError(
            "候选构建器产物冻结提交与契约不一致: "
            f"{manifest_commit} != {frozen_commit}"
        )

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与 dry-run 目标不一致")
        bounds = conn.execute(text(
            "SELECT min(trade_date), max(trade_date) FROM daily_price"
        )).one()
        if bounds.min is None:
            raise RuntimeError("daily_price 为空")
        start_date = args.start_date or str(candidates_manifest["start_date"])
        end_date = args.end_date or str(candidates_manifest["end_date"])
        if start_date > end_date:
            raise RuntimeError("start-date 晚于 end-date")
        calendar_full = load_calendar(conn, start_date, str(bounds.max))
        if not calendar_full:
            raise RuntimeError("区间内无交易日")
        if end_date not in calendar_full:
            prior = [day for day in calendar_full if day <= end_date]
            if not prior:
                raise RuntimeError(
                    f"end-date {end_date} 早于区间内第一个交易日"
                )
            end_date = prior[-1]
        end_index = calendar_full.index(end_date)
        d1_end = calendar_full[min(end_index + 1, len(calendar_full) - 1)]
        d1_end_index = calendar_full.index(d1_end)
        sim_calendar = calendar_full[:d1_end_index + 1]
        trade_calendar = calendar_full[:end_index + 1]
        warmup = (datetime.strptime(start_date, "%Y%m%d")
                  - timedelta(days=60)).strftime("%Y%m%d")
        day_frame = load_day_prices(conn, start_date, d1_end)
        index_frame = load_index_daily(conn, warmup, d1_end)
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    day_map = day_price_map(day_frame)
    cum20 = sh_cum20_map(index_frame, calendar_full)

    pool = load_theme_leaders(candidates_dir, start_date, end_date)
    pool, filter_counts = apply_overheat_filter(pool, contract)
    pool = apply_selection(pool, contract)
    pool = mark_selection(pool)
    eligible_v2 = pool[~pool["excluded"]].reset_index(drop=True)
    mother = s2_mother_map(eligible_v2, day_map, sim_calendar, contract)
    mother_key_layer = {
        (str(row.trade_date), str(row.ts_code)): str(row.layer)
        for row in eligible_v2.itertuples(index=False)
    }

    trades_all: list[dict[str, Any]] = []
    equity_all: list[dict[str, Any]] = []
    trades_by_line: dict[tuple[str, str], list[dict[str, Any]]] = {}
    equity_by_line: dict[tuple[str, str], list[dict[str, Any]]] = {}
    gates_by_line: dict[tuple[str, str], list[dict[str, Any]]] = {}
    group_by_layer: dict[str, list[dict[str, Any]]] = {}
    mother_stats_by_layer: dict[str, dict[str, Any]] = {}
    executable_by_layer: dict[str, int] = {}
    executable_by_line: dict[str, dict[str, int]] = {}

    for layer in LAYERS:
        layer_pool = pool[pool["layer"] == layer].reset_index(drop=True)
        layer_eligible = eligible_v2[eligible_v2["layer"] == layer]
        for line in ALL_LINES:
            line_cands = line_candidates(layer_pool, line)
            line_trades, line_equity = simulate_s2_account(
                line_cands, line, day_map, sim_calendar, contract, cum20,
            )
            for trade in line_trades:
                trade["layer"] = layer
                trade["line"] = line
            for row in line_equity:
                row["layer"] = layer
                row["line"] = line
            trades_all.extend(line_trades)
            equity_all.extend(line_equity)
            trades_by_line[(layer, line)] = line_trades
            equity_by_line[(layer, line)] = line_equity
        main_trades = trades_by_line[(layer, "main")]
        executable = [t for t in main_trades if t["executable"]]
        executable_by_layer[layer] = len(executable)
        executable_by_line[layer] = {
            line: len([t for t in trades_by_line[(layer, line)]
                       if t["executable"]])
            for line in GATE_LINES
        }
        mother_returns = [
            float(record["mother_net_return"])
            for key, record in mother.items()
            if mother_key_layer.get(key) == layer
            and record.get("mother_net_return") is not None
        ]
        mother_stats_by_layer[layer] = {
            "n": len(mother_returns),
            "mean": _mean(mother_returns),
            "median": _median(mother_returns),
            "elastic": elastic_stats(mother_returns),
        }
        group_by_layer[layer] = group_performance(
            executable, layer_eligible, cum20, contract,
        )
        for line in GATE_LINES:
            line_trades = trades_by_line[(layer, line)]
            line_exec = [t for t in line_trades if t["executable"]]
            gates_by_line[(layer, line)] = compute_gates_elastic(
                line_exec, line_trades,
                equity_by_line[(layer, line)],
                len(trade_calendar), contract,
            )

    hypothesis_lines = hypothesis_lines_stats_s2_3(
        trades_by_line, equity_by_line, contract,
    )
    survey = build_pool_survey(
        pool, day_map, sim_calendar, mother, contract, cum20_by_date=cum20,
    )
    survey_summary = build_survey_summary(survey, mother)

    index_benchmarks = []
    for code in INDEX_CODES:
        subset = index_frame[index_frame["ts_code"] == code].copy()
        subset["pct_chg"] = pd.to_numeric(subset["pct_chg"], errors="coerce")
        subset = subset.sort_values("trade_date")
        values = subset["pct_chg"].dropna().tolist()
        index_benchmarks.append({
            "ts_code": code,
            "n_days": len(values),
            "mean_pct": round(sum(values) / len(values), 6) if values else None,
        })

    # ---- 输出 ----
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir or (
        PROJECT_ROOT / "reports"
        / f"walk_forward_s2_3_report_{start_date}_{end_date}_{commit[:12]}_{stamp}"
    )
    output_dir = output_dir.resolve()
    reports_root = (PROJECT_ROOT / "reports").resolve()
    if output_dir.parent != reports_root:
        raise RuntimeError("dry-run 输出目录必须直接位于项目 reports/ 下")
    if output_dir.exists():
        raise RuntimeError(f"输出目录已存在，拒绝覆盖: {output_dir}")
    reports_root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".walk_forward_s2_3_",
                                      dir=reports_root))
    os.chmod(temporary, 0o700)

    outputs = contract["outputs"]
    written: dict[str, dict[str, Any]] = {}
    for filename, spec in (
        ("pool_survey.csv.gz", outputs["pool_survey"]),
        ("survey_summary.csv.gz", outputs["survey_summary"]),
        ("group_performance.csv.gz", outputs["group_performance"]),
        ("trades.csv.gz", outputs["trades"]),
        ("equity.csv.gz", outputs["equity"]),
        ("gates.csv.gz", outputs["gates"]),
        ("hypothesis_lines.csv.gz", outputs["hypothesis_lines"]),
    ):
        if filename == "pool_survey.csv.gz":
            frame = survey
        elif filename == "survey_summary.csv.gz":
            frame = survey_summary
        elif filename == "group_performance.csv.gz":
            frame = pd.DataFrame(
                [
                    {"layer": layer, **row}
                    for layer in LAYERS for row in group_by_layer[layer]
                ]
            )
        elif filename == "trades.csv.gz":
            frame = pd.DataFrame(trades_all)
        elif filename == "equity.csv.gz":
            frame = pd.DataFrame(equity_all)
        elif filename == "gates.csv.gz":
            frame = pd.DataFrame(
                [
                    {"layer": layer, "line": line, **row}
                    for layer in LAYERS for line in GATE_LINES
                    for row in gates_by_line[(layer, line)]
                ]
            )
        else:
            frame = pd.DataFrame(hypothesis_lines)
        path = temporary / filename
        rows, unique = write_csv_gz(path, frame, spec)
        os.chmod(path, 0o600)
        written[filename] = {
            "rows": rows, "unique_business_keys": unique,
            "sha256": sha256(path),
        }

    skip_totals = {
        key: int(survey[key].sum())
        for key in ("no_up_limit", "one_word_limit_up_unbuyable",
                    "no_t1_trading_day", "no_t1_price",
                    "corporate_action_unresolved", "market_state_skip",
                    "adj_symmetric_raw")
    }
    audit = {
        "mode": "walk_forward_s2_3_report",
        "frozen_commit": frozen_commit,
        "current_commit": commit,
        "git_dirty": False,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "candidates_dir": str(candidates_dir.relative_to(PROJECT_ROOT)),
        "candidates_manifest_sha256": candidates_sha,
        "database": {
            "actual_database": actual_database,
            "user": database_user,
            "transaction_read_only": read_only,
            "database_writes": 0,
        },
        "window": {
            "start_date": start_date,
            "end_date": end_date,
            "d1_end_date": d1_end,
            "n_trading_days": len(trade_calendar),
            "sim_days": len(sim_calendar),
        },
        "filters": {
            "s2_overheat": filter_counts,
            "rules": contract["filters"]["s2_overheat"],
        },
        "assumptions": {
            "replay_assumption": contract["execution"]["replay_assumption"],
            "decision_point": contract["execution"]["decision_point"],
            "buy_price_source": "t_up_limit",
            "market_state_anchor": contract["execution"]["market_state_anchor"],
            "adj_policy": contract["execution"]["adj_policy"],
            "cost_bps": contract["execution"]["cost_bps"],
            "sleeves": contract["execution"]["sleeves"],
            "exit": "main/q2/q2_top40/no_overheat=t1_open / t1_close_exit=t1_close_or_stop",
            "mother_return_source": "T 日 up_limit 买 → T+1 卖（含止损，扣 20bp）",
        },
        "counts": {
            "pool_rows": int(len(pool)),
            "theme_leader_rows": int(len(pool)),
            "by_layer": {
                layer: {
                    "layer": layer,
                    "eligible_v2": int(
                        (~pool.loc[pool["layer"] == layer, "excluded"]).sum()
                    ),
                    "overheat": int(
                        pool.loc[pool["layer"] == layer, "filter_overheat"].sum()
                    ),
                    "eligible_final": int(
                        survey.loc[survey["layer"] == layer,
                                   "eligible_final"].sum()
                    ),
                    "mother": mother_stats_by_layer[layer]["n"],
                    "executable_main": executable_by_layer[layer],
                    "main_trades": int(
                        len(trades_by_line[(layer, "main")])
                    ),
                    "q2_trades": int(
                        len(trades_by_line[(layer, "q2")])
                    ),
                    "q2_executable": executable_by_line[layer]["q2"],
                    "q2_top40_trades": int(
                        len(trades_by_line[(layer, "q2_top40")])
                    ),
                    "q2_top40_executable": executable_by_line[layer]["q2_top40"],
                    "no_overheat_trades": int(
                        len(trades_by_line[(layer, "no_overheat")])
                    ),
                    "t1_close_exit_trades": int(
                        len(trades_by_line[(layer, "t1_close_exit")])
                    ),
                }
                for layer in LAYERS
            },
            "skip_totals": skip_totals,
        },
        "data_quality": {
            "adj_symmetric_raw": skip_totals["adj_symmetric_raw"],
            "one_word_up_unbuyable": skip_totals["one_word_limit_up_unbuyable"],
            "no_up_limit": skip_totals["no_up_limit"],
            "no_t1_trading_day": skip_totals["no_t1_trading_day"],
            "no_t1_price": skip_totals["no_t1_price"],
            "corporate_action_unresolved": skip_totals[
                "corporate_action_unresolved"
            ],
            "mother_available": int(survey["mother_net_return"].notna().sum()),
        },
        "benchmarks": {"index": index_benchmarks},
        "gates": [
            {"layer": layer, "line": line, **row}
            for layer in LAYERS for line in GATE_LINES
            for row in gates_by_line[(layer, line)]
        ],
        "hypothesis_lines": hypothesis_lines,
    }
    audit_path = temporary / "audit.json"
    with audit_path.open("w", encoding="utf-8") as stream:
        json.dump(audit, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(audit_path, 0o600)
    audit_sha = sha256(audit_path)

    manifest = {
        "mode": "walk_forward_s2_3_report",
        "status": "complete",
        "start_date": start_date,
        "end_date": end_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": commit,
        "git_dirty": False,
        "frozen_commit": frozen_commit,
        "script": str(SCRIPT_PATH.relative_to(PROJECT_ROOT)),
        "script_sha256": sha256(SCRIPT_PATH),
        "core": str(CORE_PATH.relative_to(PROJECT_ROOT)),
        "core_sha256": sha256(CORE_PATH),
        "contract": str(CONTRACT_PATH.relative_to(PROJECT_ROOT)),
        "contract_sha256": sha256(CONTRACT_PATH),
        "inputs": {
            "candidates_dir": str(candidates_dir.relative_to(PROJECT_ROOT)),
            "candidates_manifest_sha256": candidates_sha,
        },
        "outputs": written,
        "audit_sha256": audit_sha,
        "database_writes": 0,
        "transaction_read_only": read_only,
    }
    manifest_path = temporary / "manifest.json"
    with manifest_path.open("w", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2, sort_keys=True)
    os.chmod(manifest_path, 0o600)
    if list(temporary.rglob("*.partial")):
        raise RuntimeError("输出目录仍存在临时文件")
    os.replace(temporary, output_dir)

    summary_by_layer = audit["counts"]["by_layer"]
    print(f"walk_forward s2_3 report 完成：{output_dir}")
    for layer in LAYERS:
        stats = summary_by_layer[layer]
        print(
            f"  {layer}: eligible_v2={stats['eligible_v2']} "
            f"/ overheat={stats['overheat']} "
            f"/ eligible_final={stats['eligible_final']} "
            f"/ mother={stats['mother']} "
            f"/ main_trades={stats['main_trades']} "
            f"/ executable={stats['executable_main']}"
        )
    lines = {
        line: int(sum(
            len(trades_by_line.get((layer, line), []))
            for layer in LAYERS
        ))
        for line in ALL_LINES
    }
    print(
        f"  选择线: q2 trades={lines['q2']} "
        f"/ q2_top40 trades={lines['q2_top40']}"
    )
    print(
        f"  对照线: no_overheat trades={lines['no_overheat']} / "
        f"t1_close_exit trades={lines['t1_close_exit']}"
    )
    print(f"  trade_dates={audit['window']['n_trading_days']}")
    print(f"  数据质量: adj_symmetric_raw={skip_totals['adj_symmetric_raw']} / "
          f"one_word={skip_totals['one_word_limit_up_unbuyable']} / "
          f"no_up_limit={skip_totals['no_up_limit']} / "
          f"no_t1={skip_totals['no_t1_trading_day'] + skip_totals['no_t1_price']} / "
          f"ca={skip_totals['corporate_action_unresolved']}")
    print("  数据库写入：0 行 / transaction_read_only=on")
    print(f"  manifest_sha256={sha256(output_dir / 'manifest.json')}")


if __name__ == "__main__":
    main()
