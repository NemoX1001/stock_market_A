import copy
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

import verify_walk_forward_v3_dry_run as verify_module  # noqa: E402
from limit_list_d_publication import sha256  # noqa: E402
from run_walk_forward_v3_dry_run import (  # noqa: E402
    build_pool_survey,
    build_survey_summary,
    sh_cum20_map,
    write_csv_gz,
)
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from walk_forward import calmar_ratio, group_performance  # noqa: E402
from walk_forward_v2 import compute_gates_v2  # noqa: E402
from walk_forward_v3 import (  # noqa: E402
    LAYERS,
    apply_v1_4_filters,
    hypothesis_lines_stats,
    load_contract,
    m5_baseline_stats,
    neutral_rank_and_cut,
    rolling_windows_v3,
    simulate_line_v3,
    v3_mother_map,
)


FROZEN_CANDIDATE_COMMIT = "99cc8b86122609149fbb7a96feb742f1094bb160"
BASELINE_REPORT_COMMIT = "253bb0e9ff9a27f41e85faa332c97caca0dde7a5"


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def price(open_: float, low: float, close: float, up: float = 11.0,
          down: float = 9.0) -> dict:
    return {
        "open": open_, "high": max(open_, close), "low": low, "close": close,
        "pre_close": open_, "up_limit": up, "down_limit": down,
        "adj_factor": 1.0,
    }


def cand(layer: str, trade_date: str, ts_code: str, amount: float = 30.0,
         excluded: bool = False, rank: float | None = 1.0,
         is_top2: bool = True, reason: str = "",
         max_board_height: float = 3.0, broad: float = 2.0,
         primary_source: str = "limit_list_d",
         source_gap: bool = False) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "excluded": excluded, "is_top2": is_top2,
        "rank_in_day": rank, "amount_yi": amount,
        "max_is_top3_u_member": False, "height_gap": 5.0,
        "circ_mv_yi": 50.0, "total_score": float("nan"),
        "d1_gap_pct": 1.5, "d1_pct_chg": 2.0,
        "primary_source": primary_source, "event_conflict": False,
        "source_gap": source_gap, "board_streak": 1.0,
        "ll_first_time": 95000.0, "ll_open_times": 1.0,
        "limit_amount_ratio": 0.5, "vol_ratio": 3.0, "turnover_rate": 10.0,
        "prev_first_board_count": 5.0, "broken_rate": 0.2,
        "max_board_height": max_board_height, "promotion_rate": 0.4,
        "sh_index_pct": 0.05, "market_amount_yi": 15000.0,
        "u_concept_count": 3.0, "broad_u_concept_count": broad,
        "max_u_member_count": 8.0, "max_u_market_share": 0.1,
        "theme_leader": False, "theme_diffusion_ge3": False,
        "d1_auction_amount": 50000000.0, "missing_reason": "",
        "exclude_reasons": reason,
    }


def build_cands(calendar: list[str]) -> pd.DataFrame:
    """每层 6 个合格候选（覆盖全部交易日）+ 2 个排除行；L1 次日分散过滤 1 行。"""
    rows: list[dict] = []
    for layer, code_prefix in (("L1", "6001"), ("L2", "6002"), ("L3", "6003")):
        for i in range(6):
            rows.append(cand(
                layer, calendar[i], f"{code_prefix}{i:02d}.SH",
                amount=30.0 + i,
                broad=4.0 if (layer == "L1" and i == 1) else 2.0,
            ))
        rows.append(cand(
            layer, calendar[6], f"{code_prefix}90.SH", excluded=True,
            rank=None, is_top2=False, reason="st_excluded",
            primary_source="kpl_list_unconfirmed", source_gap=True,
        ))
        rows.append(cand(
            layer, calendar[7], f"{code_prefix}91.SH", excluded=True,
            rank=None, is_top2=False, reason="amount_below_5_yi",
        ))
    return pd.DataFrame(rows)


def build_day_map(calendar: list[str]) -> dict:
    day_map: dict[tuple[str, str], dict] = {}
    for layer, code_prefix in (("L1", "6001"), ("L2", "6002"), ("L3", "6003")):
        for i in range(6):
            code = f"{code_prefix}{i:02d}.SH"
            d1, d2 = calendar[i + 1], calendar[i + 2]
            day_map[(d1, code)] = price(10.0, 9.9, 10.2)
            day_map[(d2, code)] = price(10.5, 10.3, 11.0)
    return day_map


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    return round(ordered[middle] if len(ordered) % 2
                 else (ordered[middle - 1] + ordered[middle]) / 2.0, 6)


def _quantile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = quantile * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    if low == high:
        return round(ordered[low], 6)
    fraction = position - low
    return round(ordered[low] * (1 - fraction) + ordered[high] * fraction, 6)


class VerifyWalkForwardV3DryRunTests(unittest.TestCase):
    def setUp(self):
        self._run = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_v3_run_", dir=RUNTIME_ROOT / "reports"
        ))
        self._cand = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_v3_cand_", dir=RUNTIME_ROOT / "reports"
        ))
        self._base = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_v3_base_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._run, 0o700)
        os.chmod(self._cand, 0o700)
        os.chmod(self._base, 0o700)
        self._calendar = calendar_days(8)
        self._contract = copy.deepcopy(load_contract())
        self._cands = build_cands(self._calendar)
        self._day_map = build_day_map(self._calendar)
        self._contract_path = None

    def tearDown(self):
        if self._contract_path is not None:
            verify_module.CONTRACT_PATH = (
                verify_module.PROJECT_ROOT / "schemas" / "walk_forward_v3.json"
            )
        shutil.rmtree(self._run, ignore_errors=True)
        shutil.rmtree(self._cand, ignore_errors=True)
        shutil.rmtree(self._base, ignore_errors=True)

    def write_contract(self) -> Path:
        path = self._run / "walk_forward_v3_test.json"
        path.write_text(json.dumps(self._contract, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def build_fixture(self) -> dict:
        """镜像 run_walk_forward_v3_dry_run 主流程生成全部产物。"""
        calendar = self._calendar
        cands = self._cands
        day_map = self._day_map
        contract = self._contract
        filtered, filter_counts = apply_v1_4_filters(cands, contract)
        filtered = neutral_rank_and_cut(filtered, contract)
        eligible = filtered[~filtered["excluded"]].reset_index(drop=True)
        mother = v3_mother_map(eligible, contract)
        survey = build_pool_survey(
            filtered, day_map, calendar, mother, contract,
        )
        index_frame = pd.DataFrame({
            "ts_code": ["000001.SH"] * len(calendar),
            "trade_date": calendar,
            "pct_chg": [0.05] * len(calendar),
        })
        cum20 = sh_cum20_map(index_frame, calendar)

        trades_all: list[dict] = []
        equity_all: list[dict] = []
        trades_by_line: dict[tuple[str, str], list[dict]] = {}
        equity_by_line: dict[tuple[str, str], list[dict]] = {}
        gates_by_layer: dict[str, list[dict]] = {}
        window_by_layer: dict[str, list[dict]] = {}
        group_by_layer: dict[str, list[dict]] = {}
        mother_stats_by_layer: dict[str, dict] = {}
        executable_by_layer: dict[str, int] = {}
        for layer in LAYERS:
            layer_eligible = eligible[eligible["layer"] == layer]
            layer_keys = set(zip(
                layer_eligible["trade_date"], layer_eligible["ts_code"]
            ))
            layer_mother = {
                key: value for key, value in mother.items()
                if key in layer_keys
            }
            for line in ("main", "d2_open_exit"):
                line_trades, line_equity = simulate_line_v3(
                    eligible, line, day_map, calendar, contract, cum20,
                    layer=layer,
                )
                trades_all.extend(line_trades)
                equity_all.extend(line_equity)
                trades_by_line[(layer, line)] = line_trades
                equity_by_line[(layer, line)] = line_equity
            main_trades = trades_by_line[(layer, "main")]
            executable = [t for t in main_trades if t["executable"]]
            executable_by_layer[layer] = len(executable)
            layer_returns = [
                float(v["mother_net_return"]) for v in layer_mother.values()
                if v.get("mother_net_return") is not None
            ]
            mother_stats_by_layer[layer] = {
                "n": len(layer_returns),
                "mean": _mean(layer_returns),
                "median": _median(layer_returns),
                "p10": _quantile(layer_returns, 0.10),
            }
            window_by_layer[layer] = rolling_windows_v3(
                filtered, layer_eligible, layer_mother, main_trades,
                calendar, contract, layer,
            )
            group_by_layer[layer] = group_performance(
                executable, layer_eligible, cum20, contract,
            )
            gates_by_layer[layer] = compute_gates_v2(
                executable, main_trades, equity_by_line[(layer, "main")],
                mother_stats_by_layer[layer], group_by_layer[layer], contract,
            )
        return {
            "cands": filtered,
            "eligible": eligible,
            "survey": survey,
            "trades": trades_all,
            "equity_rows": equity_all,
            "window_rows": [
                row for layer in LAYERS for row in window_by_layer[layer]
            ],
            "group_rows": [
                {"layer": layer, **row}
                for layer in LAYERS for row in group_by_layer[layer]
            ],
            "gate_rows": [
                {"layer": layer, **row}
                for layer in LAYERS for row in gates_by_layer[layer]
            ],
            "trades_by_line": trades_by_line,
            "equity_by_line": equity_by_line,
            "mother_stats": mother_stats_by_layer,
            "executable_by_layer": executable_by_layer,
            "cum20": cum20,
            "filter_counts": filter_counts,
        }

    def write_candidates_input(self) -> dict:
        manifest = {
            "mode": "board_ladder_v2_dry_run",
            "status": "complete",
            "start_date": self._calendar[0],
            "end_date": self._calendar[-1],
            "git_commit": FROZEN_CANDIDATE_COMMIT,
            "git_dirty": False,
        }
        manifest_path = self._cand / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        # 候选 CSV：与 fixture 同口径（v2 冻结格式，bool 列字符串化）
        cands_csv = self._cands.copy()
        for column in cands_csv.columns:
            series = cands_csv[column]
            if series.dtype == bool:
                cands_csv[column] = series.map(
                    lambda value: "True" if value else "False"
                )
            elif series.dtype == float:
                cands_csv[column] = series.map(
                    lambda value: "" if pd.isna(value) else f"{value:.10g}"
                )
            elif series.dtype == object:
                cands_csv[column] = series.map(
                    lambda value: (
                        "" if pd.isna(value)
                        else "True" if value is True
                        else "False" if value is False
                        else f"{value:.10g}" if isinstance(value, float)
                        else str(value)
                    )
                )
        path = self._cand / "candidates.csv.gz"
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            cands_csv.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        return {
            "dir": f"reports/{self._cand.name}",
            "sha256": sha256(manifest_path),
        }

    def write_baseline_input(self) -> dict:
        manifest = {
            "mode": "walk_forward_v2_report",
            "status": "complete",
            "start_date": self._calendar[0],
            "end_date": self._calendar[-1],
            "git_commit": BASELINE_REPORT_COMMIT,
            "git_dirty": False,
        }
        manifest_path = self._base / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        trades = pd.DataFrame([
            {"line": "baseline", "layer": layer,
             "trade_date": self._calendar[0], "ts_code": "600001.SH",
             "executable": "True", "net_return": "0.01"}
            for layer in LAYERS
        ])
        equity = pd.DataFrame([
            {"line": "baseline", "layer": layer,
             "trade_date": self._calendar[0], "account_equity": "1.0",
             "drawdown": "0.0"}
            for layer in LAYERS
        ])
        for filename, frame in (
            ("trades.csv.gz", trades), ("equity.csv.gz", equity)
        ):
            path = self._base / filename
            with gzip.open(path, "wt", encoding="utf-8",
                           newline="") as stream:
                frame.to_csv(stream, index=False)
            os.chmod(path, 0o600)
        return {
            "dir": f"reports/{self._base.name}",
            "sha256": sha256(manifest_path),
        }

    def write_manifest(self, manifest: dict) -> Path:
        manifest_path = self._run / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        return manifest_path

    def build_valid_run(self) -> Path:
        fixture = self.build_fixture()
        contract = self._contract
        candidates = self.write_candidates_input()
        baseline = self.write_baseline_input()
        contract["frozen_binding"]["candidates_manifest_sha256"] = \
            candidates["sha256"]
        contract["frozen_binding"]["baseline_report_manifest_sha256"] = \
            baseline["sha256"]
        m5_rows = m5_baseline_stats(
            pd.read_csv(gzip.open(
                self._base / "trades.csv.gz", "rt", encoding="utf-8"
            ), dtype=str, keep_default_na=False),
            pd.read_csv(gzip.open(
                self._base / "equity.csv.gz", "rt", encoding="utf-8"
            ), dtype=str, keep_default_na=False),
            contract,
        )
        hypothesis_lines = hypothesis_lines_stats(
            fixture["trades_by_line"], fixture["equity_by_line"],
            contract, m5_rows=m5_rows,
        )
        outputs = contract["outputs"]
        files = [
            ("pool_survey.csv.gz", outputs["pool_survey"], fixture["survey"]),
            ("survey_summary.csv.gz", outputs["survey_summary"],
             build_survey_summary(
                 fixture["cands"], fixture["eligible"],
                 fixture["filter_counts"],
             )),
            ("rolling_windows.csv.gz", outputs["rolling_windows"],
             pd.DataFrame(fixture["window_rows"])),
            ("group_performance.csv.gz", outputs["group_performance"],
             pd.DataFrame(fixture["group_rows"])),
            ("trades.csv.gz", outputs["trades"],
             pd.DataFrame(fixture["trades"])),
            ("equity.csv.gz", outputs["equity"],
             pd.DataFrame(fixture["equity_rows"])),
            ("gates.csv.gz", outputs["gates"],
             pd.DataFrame(fixture["gate_rows"])),
            ("hypothesis_lines.csv.gz", outputs["hypothesis_lines"],
             pd.DataFrame(hypothesis_lines)),
        ]
        written = {}
        for filename, spec, frame in files:
            path = self._run / filename
            rows, unique = write_csv_gz(path, frame, spec)
            os.chmod(path, 0o600)
            written[filename] = {
                "rows": rows, "unique_business_keys": unique,
                "sha256": sha256(path),
            }

        start_date, end_date = self._calendar[0], self._calendar[-1]
        by_layer = {}
        for layer in LAYERS:
            by_layer[layer] = {
                "eligible": int(
                    (fixture["eligible"]["layer"] == layer).sum()
                ),
                "top2": int(
                    fixture["eligible"].loc[
                        fixture["eligible"]["layer"] == layer, "is_top2"
                    ].sum()
                ),
                "filtered": int(
                    fixture["cands"].loc[
                        (fixture["cands"]["layer"] == layer)
                        & fixture["cands"]["filtered"]
                    ].shape[0]
                ),
                "main_trades": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer and t.get("line") == "main"
                )),
                "executable_trades": fixture["executable_by_layer"][layer],
                "d2_open_exit_trades": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer
                    and t.get("line") == "d2_open_exit"
                )),
                "d2_open_exit_executable": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer
                    and t.get("line") == "d2_open_exit"
                    and t.get("executable")
                )),
                "one_word_up_unbuyable": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer
                    and t.get("line") == "main"
                    and t.get("one_word_limit_up_unbuyable")
                )),
                "market_state_skip": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer
                    and t.get("line") == "main"
                    and t.get("market_state_skip")
                )),
                "mother_executable": fixture["mother_stats"][layer]["n"],
                "rolling_windows": len([
                    row for row in fixture["window_rows"]
                    if row["layer"] == layer
                ]),
            }
        lines = {
            line: {
                "trades": int(sum(
                    len(fixture["trades_by_line"].get((layer, line), []))
                    for layer in LAYERS
                )),
                "executable": int(sum(
                    1 for layer in LAYERS
                    for t in fixture["trades_by_line"].get((layer, line), [])
                    if t.get("executable")
                )),
            }
            for line in ("main", "d2_open_exit")
        }
        audit = {
            "mode": "walk_forward_v3_report",
            "window": {
                "start_date": start_date,
                "end_date": end_date,
                "d2_end_date": end_date,
                "n_trading_days": len(self._calendar),
                "sim_days": len(self._calendar),
            },
            "filters": {"v1_4": fixture["filter_counts"]},
            "assumptions": {
                "replay_assumption": "d1_open_proxy_for_auction",
                "buy_price_proxy": "d1_open",
                "stop_anchor_proxy": "d1_open",
                "cost_bps": contract["execution"]["cost_bps"],
                "sleeves": contract["execution"]["sleeves"],
                "exit": "main=d2_close / d2_open_exit=d2_open",
                "mother_return_source": "v2 csv d1_gap_pct/d1_pct_chg 合成（扣 20bp）",
            },
            "counts": {
                "event_rows": int(len(fixture["survey"])),
                "by_layer": by_layer,
                "lines": lines,
            },
            "data_quality": {
                "d1_price_missing": int(
                    (fixture["survey"]["has_d1_price"] == False).sum()  # noqa: E712
                ),
                "d1_price_missing_rate": round(
                    float((fixture["survey"]["has_d1_price"] == False).mean()),  # noqa: E712
                    6,
                ),
                "mother_return_available": int(
                    fixture["survey"]["mother_net_return"].notna().sum()
                ),
            },
            "database": {
                "transaction_read_only": "on",
                "database_writes": 0,
            },
            "benchmarks": {
                "calmar_by_layer": {
                    layer: calmar_ratio([
                        row for row in fixture["equity_rows"]
                        if row.get("layer") == layer
                        and row.get("line") == "main"
                    ])
                    for layer in LAYERS
                },
            },
            "gates": fixture["gate_rows"],
            "hypothesis_lines": hypothesis_lines,
        }
        audit_path = self._run / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)

        manifest = {
            "mode": "walk_forward_v3_report",
            "status": "complete",
            "start_date": start_date,
            "end_date": end_date,
            "git_commit": "0" * 40,
            "git_dirty": False,
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "inputs": {
                "candidates_dir": candidates["dir"],
                "candidates_manifest_sha256": candidates["sha256"],
                "baseline_dir": baseline["dir"],
                "baseline_report_manifest_sha256": baseline["sha256"],
            },
            "outputs": written,
            "audit_sha256": sha256(audit_path),
            "database_writes": 0,
            "transaction_read_only": "on",
        }
        self.write_manifest(manifest)
        self._contract_path = self.write_contract()
        verify_module.CONTRACT_PATH = self._contract_path
        return self._run

    def read_file(self, filename: str) -> pd.DataFrame:
        return pd.read_csv(
            gzip.open(self._run / filename, "rt", encoding="utf-8"),
            dtype=str, keep_default_na=False,
        )

    def rebuild_file(self, filename: str, frame: pd.DataFrame,
                     rehash: bool = True) -> None:
        path = self._run / filename
        columns = self._contract["outputs"][
            verify_module.FILES[filename][0]
        ]["output_columns"]
        if rehash:
            frame = frame.copy()
            hash_columns = [c for c in columns if c != "row_hash"]
            bool_columns = verify_module.BOOL_CSV_COLUMNS.get(filename, set())
            frame["row_hash"] = verify_module.rebuild_row_hash(
                frame, hash_columns, bool_columns,
            )
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        manifest_path = self._run / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        record = manifest["outputs"][filename]
        record["sha256"] = sha256(path)
        record["rows"] = len(frame)
        keys = verify_module.FILES[filename][1]
        record["unique_business_keys"] = int(
            frame[keys].drop_duplicates().shape[0]
        )
        self.write_manifest(manifest)

    def test_valid_run_passes(self):
        result = verify_module.verify_run_dir(
            self.build_valid_run(), check_environment=False
        )
        self.assertEqual(result["eligible"], 17)
        self.assertEqual(result["filtered"], 1)
        self.assertEqual(result["main_trades"], 17)
        self.assertEqual(result["executable"], 17)
        self.assertEqual(result["d2_open_executable"], 17)
        self.assertEqual(result["by_layer"],
                         {"L1": 5, "L2": 6, "L3": 6})
        self.assertEqual(result["trade_dates"], 8)
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")
        # 8 张输出全部通过逐行哈希与业务键唯一
        self.assertEqual(len(result["per_file"]), 8)
        for filename, (rows, keys) in result["per_file"].items():
            self.assertGreaterEqual(rows, 0)
            self.assertEqual(keys, rows)

    def test_rejects_row_hash_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        frame.loc[0, "row_hash"] = "0" * 64
        self.rebuild_file("trades.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_filter_flag_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("pool_survey.csv.gz")
        # 一致地新增一个分散过滤行（保持内部不变量，但违反冻结候选重放）
        idx = frame.index[
            (frame["layer"] == "L2")
            & (frame["trade_date"] == self._calendar[0])
            & (frame["excluded"] == "False")
        ][0]
        for column in ("filter_dispersion", "filtered", "excluded"):
            frame.loc[idx, column] = "True"
        frame.loc[idx, "eligible_final"] = "False"
        frame.loc[idx, "rank_in_day"] = ""
        frame.loc[idx, "is_top2"] = "False"
        frame.loc[idx, "exclude_reasons"] = (
            "st_excluded;dispersion_broad_u_concept_count_ge3"
        )
        frame.loc[idx, "mother_net_return"] = ""
        self.rebuild_file("pool_survey.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "过滤/截断与冻结候选重放不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_pool_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("pool_survey.csv.gz")
        excluded_idx = frame.index[frame["excluded"] == "True"][0]
        frame.loc[excluded_idx, "exclude_reasons"] = ""
        self.rebuild_file("pool_survey.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "pool_survey 业务不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_trades_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        frame.loc[0, "line"] = "m5_baseline"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_exit_reason_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        # d2_open 出口线不可用 d2_close 原因
        d2_open_idx = frame.index[frame["line"] == "d2_open_exit"][0]
        frame.loc[d2_open_idx, "exit_reason"] = "d2_close"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_equity_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("equity.csv.gz")
        frame.loc[0, "line"] = "m5_baseline"
        self.rebuild_file("equity.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "equity 净值不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_recompute_filter_matches_module(self):
        out, _ = apply_v1_4_filters(self._cands, self._contract)
        out = neutral_rank_and_cut(out, self._contract)
        eligible = out[~out["excluded"]]
        # 候选 CSV 字符串化后重放应与模块结果一致
        cands_csv = self._cands.copy()
        cands_csv["excluded"] = cands_csv["excluded"].map(
            lambda value: "True" if value else "False"
        )
        cands_csv["is_top2"] = cands_csv["is_top2"].map(
            lambda value: "True" if value else "False"
        )
        cands_csv["max_board_height"] = cands_csv["max_board_height"].map(
            lambda value: f"{value:.10g}"
        )
        cands_csv["broad_u_concept_count"] = cands_csv[
            "broad_u_concept_count"
        ].map(lambda value: f"{value:.10g}")
        cands_csv["amount_yi"] = cands_csv["amount_yi"].map(
            lambda value: f"{value:.10g}"
        )
        cands_csv["rank_in_day"] = cands_csv["rank_in_day"].map(
            lambda value: "" if pd.isna(value) else f"{value:.10g}"
        )
        expected = verify_module.recompute_filter_and_cut(
            cands_csv, self._contract,
        )
        for row in out.itertuples(index=False):
            exp = expected[(row.layer, row.trade_date, row.ts_code)]
            self.assertEqual(exp["excluded"], bool(row.excluded))
            self.assertEqual(exp["filtered"],
                             bool(row.filter_overheat or row.filter_dispersion))
            self.assertEqual(exp["eligible_final"], not bool(row.excluded))
            self.assertEqual(exp["is_top2"], bool(row.is_top2))
            if not pd.isna(row.rank_in_day):
                self.assertEqual(exp["rank_in_day"], int(row.rank_in_day))
            else:
                self.assertIsNone(exp["rank_in_day"])

    def test_survey_summary_overheat_days_matches_builder_semantics(self):
        # 过热行过滤后 excluded=True，验收器必须按 filter_overheat 行统计
        # 去重交易日，而不是按 excluded=="False"（否则过热日恒为 0）。
        pool = pd.DataFrame([
            {"layer": "L1", "trade_date": "20250116", "excluded": "True",
             "is_top2": "False", "filtered": "True",
             "filter_overheat": "True", "filter_dispersion": "False",
             "exclude_reasons": "overheat_day_max_board_height_ge7",
             "missing_reason": ""},
            {"layer": "L2", "trade_date": "20250116", "excluded": "True",
             "is_top2": "False", "filtered": "True",
             "filter_overheat": "True", "filter_dispersion": "False",
             "exclude_reasons": "overheat_day_max_board_height_ge7",
             "missing_reason": ""},
            {"layer": "L1", "trade_date": "20250120", "excluded": "True",
             "is_top2": "False", "filtered": "True",
             "filter_overheat": "True", "filter_dispersion": "False",
             "exclude_reasons": "overheat_day_max_board_height_ge7",
             "missing_reason": ""},
            {"layer": "L1", "trade_date": "20250121", "excluded": "False",
             "is_top2": "True", "filtered": "False",
             "filter_overheat": "False", "filter_dispersion": "False",
             "exclude_reasons": "", "missing_reason": ""},
        ])
        summary = verify_module.recompute_survey_summary(pool)
        overheat_days = summary[
            (summary["summary_type"] == "filter")
            & (summary["summary_key"] == "overheat_days")
        ]
        self.assertEqual(len(overheat_days), 1)
        self.assertEqual(overheat_days.iloc[0]["value"], "2")
        l1_overheat = summary[
            (summary["layer"] == "L1")
            & (summary["summary_type"] == "filter")
            & (summary["summary_key"] == "overheat_rows")
        ]
        self.assertEqual(l1_overheat.iloc[0]["value"], "2")
        self.assertIn("20250116", summary["summary_key"].tolist())


if __name__ == "__main__":
    unittest.main()
