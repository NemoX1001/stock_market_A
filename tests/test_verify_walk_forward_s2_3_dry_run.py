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

import verify_walk_forward_s2_3_dry_run as verify_module  # noqa: E402
from limit_list_d_publication import sha256  # noqa: E402
from run_walk_forward_s2_3_dry_run import (  # noqa: E402
    build_pool_survey,
    build_survey_summary,
    load_theme_leaders,
    write_csv_gz,
)
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from walk_forward import group_performance  # noqa: E402
from walk_forward_s2_3 import (  # noqa: E402
    ALL_LINES,
    GATE_LINES,
    LAYERS,
    apply_overheat_filter,
    apply_selection,
    compute_gates_elastic,
    hypothesis_lines_stats_s2_3,
    line_candidates,
    load_contract,
    mark_selection,
    s2_mother_map,
    simulate_s2_account,
)


FROZEN_CANDIDATE_COMMIT = "99cc8b86122609149fbb7a96feb742f1094bb160"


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


def cand(trade_date: str, ts_code: str, layer: str,
         max_board_height: float = 3.0, excluded: bool = False,
         limit_amount_ratio: float | str = 0.5,
         ll_first_time: float | str = 95000.0,
         turnover_rate: float | str = 10.0) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "excluded": excluded, "is_top2": True,
        "rank_in_day": 1.0, "board_streak": "1",
        "primary_source": "limit_list_d", "event_conflict": False,
        "source_gap": False, "ll_first_time": ll_first_time,
        "ll_open_times": 1.0, "limit_amount_ratio": limit_amount_ratio,
        "amount_yi": 30.0, "vol_ratio": 3.0, "circ_mv_yi": 50.0,
        "turnover_rate": turnover_rate, "prev_first_board_count": 5.0,
        "broken_rate": 0.2, "max_board_height": max_board_height,
        "promotion_rate": 0.4, "sh_index_pct": 0.05,
        "market_amount_yi": 15000.0, "u_concept_count": 3.0,
        "broad_u_concept_count": 2.0, "max_u_member_count": 8.0,
        "max_u_market_share": 0.1, "max_is_top3_u_member": False,
        "theme_leader": True, "theme_diffusion_ge3": True,
        "height_gap": 5.0, "d1_gap_pct": 1.5, "d1_auction_amount": 5.0,
        "d1_pct_chg": 2.0, "missing_reason": "", "exclude_reasons": "",
    }


CANDIDATE_COLUMNS = [
    "trade_date", "ts_code", "name", "primary_source", "event_conflict",
    "source_gap", "board_streak", "layer", "ll_first_time", "ll_open_times",
    "ll_amount", "ll_limit_amount", "ll_float_mv", "ll_total_mv",
    "ll_turnover_ratio", "ll_fd_amount", "limit_amount_ratio",
    "prev_first_board_count", "broken_count", "broken_rate",
    "max_board_height", "promotion_rate", "sh_index_pct", "market_amount_yi",
    "market_amount_ratio_5d", "amount_yi", "vol_ratio", "circ_mv_yi",
    "turnover_rate", "open_position", "amplitude", "prev5_pct_chg",
    "top_list_event_count", "concept_count", "u_concept_count",
    "broad_u_concept_count", "max_hot_num", "mean_hot_num",
    "max_u_member_count", "mean_u_member_ratio", "max_u_market_share",
    "max_is_top3_u_member", "theme_leader", "theme_diffusion_ge3",
    "height_gap", "d1_gap_pct", "d1_auction_amount", "d1_amount_rank",
    "d1_volume_ratio", "d1_turnover_rate", "d1_market_amount_total",
    "d1_gap_positive_ratio", "d1_symbol_count", "d1_open_pct",
    "d1_amplitude", "d1_pct_chg", "missing_reason", "excluded",
    "exclude_reasons", "rank_in_day", "is_top2", "decision_time_scope",
    "auction_scope", "row_hash",
]


class VerifyWalkForwardS2DryRunTests(unittest.TestCase):
    def setUp(self):
        self._run = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_s2_run_", dir=RUNTIME_ROOT / "reports"
        ))
        self._cand = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_s2_cand_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._run, 0o700)
        os.chmod(self._cand, 0o700)
        self._calendar = calendar_days(8)
        self._contract = copy.deepcopy(load_contract())
        self.set_selection_medians()
        self._contract_path = None

    def tearDown(self):
        if self._contract_path is not None:
            verify_module.CONTRACT_PATH = (
                verify_module.PROJECT_ROOT / "schemas" / "walk_forward_s2_3.json"
            )
        shutil.rmtree(self._run, ignore_errors=True)
        shutil.rmtree(self._cand, ignore_errors=True)

    def write_contract(self) -> Path:
        path = self._run / "walk_forward_s2_test.json"
        path.write_text(json.dumps(self._contract, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def build_cands(self) -> pd.DataFrame:
        frame = pd.DataFrame(self.candidate_rows())
        for column in CANDIDATE_COLUMNS:
            if column not in frame.columns:
                frame[column] = ""
        return frame[CANDIDATE_COLUMNS]

    def candidate_rows(self) -> list[dict]:
        cal = self._calendar
        return [
            cand(cal[1], "600001.SH", "L1", limit_amount_ratio=0.8,
                 ll_first_time=93000.0, turnover_rate=18.0),
            cand(cal[2], "600002.SH", "L1", max_board_height=8.0,
                 limit_amount_ratio=0.02, ll_first_time=120000.0,
                 turnover_rate=4.0),
            cand(cal[3], "600003.SH", "L1", limit_amount_ratio=0.3,
                 ll_first_time=100000.0, turnover_rate=22.0),
            cand(cal[4], "600004.SH", "L1", limit_amount_ratio=0.05,
                 ll_first_time=115000.0, turnover_rate=6.0),
            cand(cal[5], "600005.SH", "L1", excluded=True,
                 limit_amount_ratio=0.9, ll_first_time=90000.0,
                 turnover_rate=30.0),
            cand(cal[3], "600101.SH", "L2", limit_amount_ratio=0.4,
                 ll_first_time=105000.0),
            cand(cal[4], "600102.SH", "L2", limit_amount_ratio=0.06,
                 ll_first_time=112000.0),
            cand(cal[5], "600103.SH", "L2", limit_amount_ratio=0.2,
                 ll_first_time=108000.0),
            cand(cal[6], "600104.SH", "L2", limit_amount_ratio=0.7,
                 ll_first_time=94000.0),
            cand(cal[4], "600201.SH", "L3", limit_amount_ratio=0.15,
                 ll_first_time=109000.0),
            cand(cal[5], "600202.SH", "L3", limit_amount_ratio=0.6,
                 ll_first_time=96000.0),
            cand(cal[6], "600203.SH", "L3", limit_amount_ratio=0.03,
                 ll_first_time=118000.0),
            cand(cal[7], "600204.SH", "L3", limit_amount_ratio=0.1,
                 ll_first_time=113000.0),
        ]

    def set_selection_medians(self) -> None:
        rows = [row for row in self.candidate_rows()
                if not row["excluded"]]
        med_ft = float(pd.Series([float(row["ll_first_time"])
                                  for row in rows]).median())
        self._contract["selection_layers"] = {
            "medians_anchor": {
                "population": "synthetic eligible rows",
                "ll_first_time_median": med_ft,
            },
            "main": {"name": "M6 v2 判定线", "condition": "test", "gate": True},
            "q2": {"name": "换手高", "condition": "test", "gate": True},
            "q2_top40": {"name": "换手前40%", "condition": "test",
                         "gate": True},
        }

    def build_day_map(self) -> dict:
        cal = self._calendar
        day_map: dict[tuple[str, str], dict] = {}
        entries = [
            ("600001.SH", 1), ("600002.SH", 2), ("600003.SH", 3),
            ("600004.SH", 4), ("600005.SH", 5),
            ("600101.SH", 3), ("600102.SH", 4), ("600103.SH", 5),
            ("600104.SH", 6),
            ("600201.SH", 4), ("600202.SH", 5), ("600203.SH", 6),
            ("600204.SH", 7),
        ]
        for code, day_index in entries:
            day_map[(cal[day_index], code)] = price(11.0, 10.8, 11.0)
            if day_index + 1 < len(cal):
                day_map[(cal[day_index + 1], code)] = price(
                    11.2, 10.9, 11.5
                )
        return day_map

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
        path = self._cand / "candidates.csv.gz"
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            self.build_cands().to_csv(stream, index=False)
        os.chmod(path, 0o600)
        return {
            "dir": f"reports/{self._cand.name}",
            "sha256": sha256(manifest_path),
        }

    def build_fixture(self) -> dict:
        cal = self._calendar
        contract = self._contract
        cands = load_theme_leaders(self._cand, cal[0], cal[-1])
        pool, filter_counts = apply_overheat_filter(cands, contract)
        pool = apply_selection(pool, contract)
        pool = mark_selection(pool)
        eligible_v2 = pool[~pool["excluded"]].reset_index(drop=True)
        day_map = self.build_day_map()
        mother = s2_mother_map(eligible_v2, day_map, cal, contract)
        cum20 = {date: (3.0 if date == cal[1] else 0.5) for date in cal}

        trades_all: list[dict] = []
        equity_all: list[dict] = []
        trades_by_line: dict[tuple[str, str], list[dict]] = {}
        equity_by_line: dict[tuple[str, str], list[dict]] = {}
        gates_by_line: dict[tuple[str, str], list[dict]] = {}
        group_by_layer: dict[str, list[dict]] = {}
        executable_by_layer: dict[str, int] = {}
        executable_by_line: dict[str, dict[str, int]] = {}
        for layer in LAYERS:
            layer_pool = pool[pool["layer"] == layer].reset_index(drop=True)
            layer_eligible = eligible_v2[eligible_v2["layer"] == layer]
            for line in ALL_LINES:
                line_cands = line_candidates(layer_pool, line)
                line_trades, line_equity = simulate_s2_account(
                    line_cands, line, day_map, cal, contract, cum20,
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
            group_by_layer[layer] = group_performance(
                executable, layer_eligible, cum20, contract,
            )
            for line in GATE_LINES:
                line_trades = trades_by_line[(layer, line)]
                line_exec = [t for t in line_trades if t["executable"]]
                gates_by_line[(layer, line)] = compute_gates_elastic(
                    line_exec, line_trades,
                    equity_by_line[(layer, line)],
                    len(cal), contract,
                )
        survey = build_pool_survey(
            pool, day_map, cal, mother, contract, cum20_by_date=cum20,
        )
        survey_summary = build_survey_summary(survey, mother)
        hypothesis_lines = hypothesis_lines_stats_s2_3(
            trades_by_line, equity_by_line, contract,
        )
        return {
            "pool": pool,
            "survey": survey,
            "survey_summary": survey_summary,
            "trades": trades_all,
            "equity": equity_all,
            "trades_by_line": trades_by_line,
            "equity_by_line": equity_by_line,
            "gate_rows": [
                {"layer": layer, "line": line, **row}
                for layer in LAYERS for line in GATE_LINES
                for row in gates_by_line[(layer, line)]
            ],
            "group_rows": [
                {"layer": layer, **row}
                for layer in LAYERS for row in group_by_layer[layer]
            ],
            "hypothesis_lines": hypothesis_lines,
            "executable_by_layer": executable_by_layer,
            "executable_by_line": executable_by_line,
            "filter_counts": filter_counts,
            "cum20": cum20,
        }

    def build_valid_run(self) -> Path:
        candidates = self.write_candidates_input()
        contract = self._contract
        contract["frozen_binding"]["candidates_manifest_sha256"] = \
            candidates["sha256"]
        fixture = self.build_fixture()
        outputs = contract["outputs"]
        files = [
            ("pool_survey.csv.gz", outputs["pool_survey"], fixture["survey"]),
            ("survey_summary.csv.gz", outputs["survey_summary"],
             fixture["survey_summary"]),
            ("group_performance.csv.gz", outputs["group_performance"],
             pd.DataFrame(fixture["group_rows"])),
            ("trades.csv.gz", outputs["trades"],
             pd.DataFrame(fixture["trades"])),
            ("equity.csv.gz", outputs["equity"],
             pd.DataFrame(fixture["equity"])),
            ("gates.csv.gz", outputs["gates"],
             pd.DataFrame(fixture["gate_rows"])),
            ("hypothesis_lines.csv.gz", outputs["hypothesis_lines"],
             pd.DataFrame(fixture["hypothesis_lines"])),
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
            layer_pool = fixture["pool"][fixture["pool"]["layer"] == layer]
            layer_survey = fixture["survey"][
                fixture["survey"]["layer"] == layer
            ]
            by_layer[layer] = {
                "eligible_v2": int((~layer_pool["excluded"]).sum()),
                "overheat": int(layer_pool["filter_overheat"].sum()),
                "eligible_final": int(layer_survey["eligible_final"].sum()),
                "mother": int(
                    layer_survey["mother_net_return"].notna().sum()
                ),
                "executable_main": fixture["executable_by_layer"][layer],
                "main_trades": len(
                    fixture["trades_by_line"][(layer, "main")]
                ),
                "q2_trades": len(
                    fixture["trades_by_line"][(layer, "q2")]
                ),
                "q2_executable": fixture["executable_by_line"][layer][
                    "q2"
                ],
                "q2_top40_trades": len(
                    fixture["trades_by_line"][(layer, "q2_top40")]
                ),
                "q2_top40_executable": fixture["executable_by_line"][layer][
                    "q2_top40"
                ],
                "no_overheat_trades": len(
                    fixture["trades_by_line"][(layer, "no_overheat")]
                ),
                "t1_close_exit_trades": len(
                    fixture["trades_by_line"][(layer, "t1_close_exit")]
                ),
            }
        skip_totals = {
            key: int(fixture["survey"][key].sum())
            for key in ("no_up_limit", "one_word_limit_up_unbuyable",
                        "no_t1_trading_day", "no_t1_price",
                        "corporate_action_unresolved", "market_state_skip",
                        "adj_symmetric_raw")
        }
        audit = {
            "mode": "walk_forward_s2_3_report",
            "current_commit": "0" * 40,
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "window": {
                "start_date": start_date,
                "end_date": end_date,
                "d1_end_date": end_date,
                "n_trading_days": len(self._calendar),
                "sim_days": len(self._calendar),
            },
            "filters": {"s2_overheat": fixture["filter_counts"]},
            "counts": {
                "pool_rows": int(len(fixture["pool"])),
                "by_layer": by_layer,
                "skip_totals": skip_totals,
            },
            "data_quality": {
                "mother_available": int(
                    fixture["survey"]["mother_net_return"].notna().sum()
                ),
            },
            "gates": fixture["gate_rows"],
            "hypothesis_lines": fixture["hypothesis_lines"],
        }
        audit_path = self._run / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)

        manifest = {
            "mode": "walk_forward_s2_3_report",
            "status": "complete",
            "start_date": start_date,
            "end_date": end_date,
            "git_commit": "0" * 40,
            "git_dirty": False,
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "inputs": {
                "candidates_dir": candidates["dir"],
                "candidates_manifest_sha256": candidates["sha256"],
            },
            "outputs": written,
            "audit_sha256": sha256(audit_path),
            "database_writes": 0,
            "transaction_read_only": "on",
        }
        manifest_path = self._run / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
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
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)

    def test_valid_run_passes(self):
        result = verify_module.verify_run_dir(
            self.build_valid_run(), check_environment=False
        )
        self.assertEqual(result["pool_rows"], 5)
        self.assertEqual(result["trades"], 12)
        self.assertEqual(result["equity"], 40)
        self.assertEqual(result["gates"], 18)
        self.assertEqual(len(result["files"]), 7)
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")
        by_layer = result["audit"]["counts"]["by_layer"]
        self.assertEqual(by_layer["L1"]["eligible_v2"], 4)
        self.assertEqual(by_layer["L1"]["overheat"], 1)
        self.assertEqual(by_layer["L1"]["eligible_final"], 3)
        self.assertEqual(by_layer["L1"]["mother"], 4)
        self.assertEqual(by_layer["L1"]["executable_main"], 1)
        self.assertEqual(by_layer["L1"]["main_trades"], 2)
        self.assertEqual(by_layer["L1"]["q2_executable"], 1)
        self.assertEqual(by_layer["L1"]["q2_top40_executable"], 1)

    def test_rejects_row_hash_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        frame.loc[0, "row_hash"] = "0" * 64
        self.rebuild_file("trades.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_trades_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        executable = frame["executable"].eq("True")
        frame.loc[executable, "no_up_limit"] = "True"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_exit_reason_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        mask = frame["line"].eq("main") & frame["executable"].eq("True")
        frame.loc[mask, "exit_reason"] = "d1_close"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_executable_adj_symmetric_raw_tolerated(self):
        # U13：adj_symmetric_raw 是对称兜底的数据质量标记，不是不可成交原因
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        executable = frame["executable"].eq("True")
        frame.loc[executable, "adj_symmetric_raw"] = "True"
        self.rebuild_file("trades.csv.gz", frame)
        self.assertEqual(
            verify_module.check_trades(
                self.read_file("trades.csv.gz"), copy.deepcopy(self._contract)
            ),
            0,
        )

    def test_trades_vs_pool_cb_skip_precedence(self):
        # 熔断 lockout 先于价格检查（v1.2 冻结顺序）：cb-skip 行不与 pool 逐标志比对
        pool = pd.DataFrame([{
            "layer": "L1", "trade_date": "20250102", "ts_code": "600001.SH",
            "eligible_final": "True", "excluded": "False",
            "no_up_limit": "False", "one_word_limit_up_unbuyable": "False",
            "no_t1_trading_day": "False", "no_t1_price": "False",
            "corporate_action_unresolved": "True",
            "market_state_skip": "False", "adj_symmetric_raw": "False",
        }])
        trades = pd.DataFrame([{
            "layer": "L1", "line": "main", "trade_date": "20250102",
            "ts_code": "600001.SH",
            "no_up_limit": "False", "one_word_limit_up_unbuyable": "False",
            "no_t1_trading_day": "False", "no_t1_price": "False",
            "corporate_action_unresolved": "False",
            "market_state_skip": "False", "circuit_breaker_skip": "True",
            "adj_symmetric_raw": "False",
        }])
        self.assertEqual(verify_module.check_trades_vs_pool(trades, pool, self._contract), 0)

    def test_trades_vs_pool_mskip_precedence(self):
        # 市场状态空仓占位记录不评估价格类标志；pool 的 adj_symmetric_raw 是母样本
        # 质量标记（mskip 日仍计算），与交易层入口路径语义不同，不做逐标志比对
        pool = pd.DataFrame([{
            "layer": "L1", "trade_date": "20250102", "ts_code": "600001.SH",
            "eligible_final": "True", "excluded": "False",
            "no_up_limit": "False", "one_word_limit_up_unbuyable": "False",
            "no_t1_trading_day": "False", "no_t1_price": "False",
            "corporate_action_unresolved": "False",
            "market_state_skip": "True", "adj_symmetric_raw": "True",
        }])
        trades = pd.DataFrame([{
            "layer": "L1", "line": "main", "trade_date": "20250102",
            "ts_code": "600001.SH",
            "no_up_limit": "False", "one_word_limit_up_unbuyable": "False",
            "no_t1_trading_day": "False", "no_t1_price": "False",
            "corporate_action_unresolved": "True",
            "market_state_skip": "True", "circuit_breaker_skip": "False",
            "adj_symmetric_raw": "False",
        }])
        self.assertEqual(verify_module.check_trades_vs_pool(trades, pool, self._contract), 0)
        trades.loc[0, "market_state_skip"] = "False"
        self.assertGreater(verify_module.check_trades_vs_pool(trades, pool, self._contract), 0)

    def test_rejects_equity_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("equity.csv.gz")
        frame.loc[0, "account_equity"] = "9.0"
        self.rebuild_file("equity.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "equity 净值不变量"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_pool_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("pool_survey.csv.gz")
        frame.loc[0, "eligible_final"] = (
            "False" if frame.loc[0, "eligible_final"] == "True" else "True"
        )
        self.rebuild_file("pool_survey.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "pool_survey 业务不变量"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_pool_vs_candidates_mismatch(self):
        run_dir = self.build_valid_run()
        frame = pd.read_csv(
            gzip.open(self._cand / "candidates.csv.gz", "rt",
                      encoding="utf-8"),
            dtype=str, keep_default_na=False,
        )
        frame.loc[0, "theme_leader"] = (
            "True" if frame.loc[0, "theme_leader"] == "False" else "False"
        )
        with gzip.open(self._cand / "candidates.csv.gz", "wt",
                       encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        with self.assertRaisesRegex(RuntimeError, "冻结候选重放不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_gate_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("gates.csv.gz")
        frame.loc[0, "passed"] = (
            "False" if frame.loc[0, "passed"] == "True" else "True"
        )
        self.rebuild_file("gates.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "弹性门禁判定"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_hypothesis_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("hypothesis_lines.csv.gz")
        frame.loc[0, "mean_net"] = "0.99"
        self.rebuild_file("hypothesis_lines.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "hypothesis_lines"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_q2_flag_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("pool_survey.csv.gz")
        frame.loc[0, "q2"] = (
            "False" if frame.loc[0, "q2"] == "True" else "True"
        )
        self.rebuild_file("pool_survey.csv.gz", frame)
        with self.assertRaisesRegex(
                RuntimeError, "冻结候选重放不一致|业务不变量|交叉核对"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_median_anchor_mismatch(self):
        run_dir = self.build_valid_run()
        manifest_path = self._run / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self._contract["selection_layers"]["medians_anchor"][
            "ll_first_time_median"
        ] = 123456.0
        contract_path = self.write_contract()
        verify_module.CONTRACT_PATH = contract_path
        with self.assertRaisesRegex(RuntimeError, "中位与冻结候选重算不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_manifest_binding(self):
        run_dir = self.build_valid_run()
        manifest_path = self._run / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["inputs"]["candidates_manifest_sha256"] = "0" * 64
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        with self.assertRaisesRegex(RuntimeError, "候选清单 SHA-256"):
            verify_module.verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
