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

import verify_walk_forward_v1_4_dry_run as verify_module  # noqa: E402
from limit_list_d_publication import sha256  # noqa: E402
from run_walk_forward_v1_4_dry_run import (  # noqa: E402
    build_pool_survey,
    build_survey_summary,
    sh_cum20_map,
    write_csv_gz,
)
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from walk_forward_v1_4 import (  # noqa: E402
    calmar_ratio,
    compute_gates,
    group_performance,
    load_contract,
    mother_signal_returns,
    rolling_windows,
    simulate_main_account,
)


FROZEN_CANDIDATE_COMMIT = "eb33675d18caff73d69ae0c63e0b0d4f3a0d4179"


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def index_pcts(calendar: list[str]) -> list[float]:
    """逐日 000001.SH pct_chg；与 build_fixture 的 index_frame 共用同一口径。"""
    values = [0.5, 1.0, 1.0, -1.0, -3.0]
    return (values + [0.0] * len(calendar))[:len(calendar)]


def price(open_: float, low: float, close: float, up: float = 11.0,
          down: float = 9.0) -> dict:
    return {
        "open": open_, "high": max(open_, close), "low": low, "close": close,
        "pre_close": open_, "up_limit": up, "down_limit": down,
        "adj_factor": 1.0,
    }


def build_cands(calendar: list[str]) -> pd.DataFrame:
    rows = []
    circs = [40, 80, 150, 300, 600, 800, 800, 800, 800, 800, 800, 800]
    pcts = index_pcts(calendar)
    for i, date in enumerate(calendar):
        rows.append({
            "trade_date": date, "ts_code": f"600{i:03d}.SH",
            "name": "测试股份", "primary_source": "limit_list_d",
            "event_conflict": False, "source_gap": False,
            "ll_first_time": 95000.0, "ll_open_times": 1,
            "limit_amount_ratio": 0.5, "amount_yi": 30.0, "vol_ratio": 3.0,
            "circ_mv_yi": circs[i], "turnover_rate": 10.0,
            "prev_first_board_count": 10, "broken_rate": 0.2,
            "max_board_height": 5, "promotion_rate": 0.4,
            "sh_index_pct": pcts[i], "market_amount_yi": 15000.0,
            "concept_count": 3.0, "broad_u_concept_count": 3.0,
            "max_u_market_share": 0.1, "max_is_top3_u_member": True,
            "d1_gap_pct": "" if i == 2 else 1.5,
            "d1_auction_amount": 50000000.0,
            "score_event": 0.5, "score_theme": 0.5, "score_fund": 0.5,
            "score_market": 0.5, "total_score": 0.5, "missing_reason": "",
            "excluded": False, "exclude_reasons": "", "rank_in_day": 1.0,
            "is_top2": True, "filter_overheat": False,
            "filter_dispersion": False,
        })
    rows.append({
        **rows[0], "trade_date": calendar[0], "ts_code": "600101.SH",
        "excluded": True, "exclude_reasons": "st_excluded",
        "rank_in_day": None, "is_top2": False, "filter_overheat": False,
        "filter_dispersion": False,
    })
    rows.append({
        **rows[0], "trade_date": calendar[3], "ts_code": "600103.SH",
        "excluded": True, "exclude_reasons": "amount_below_5_yi",
        "rank_in_day": None, "is_top2": False, "filter_overheat": False,
        "filter_dispersion": False,
    })
    rows.append({
        **rows[0], "trade_date": calendar[1], "ts_code": "600104.SH",
        "excluded": True,
        "exclude_reasons": "filter_overheat_max_board_height_ge_7",
        "rank_in_day": None, "is_top2": False, "filter_overheat": True,
        "filter_dispersion": False,
    })
    rows.append({
        **rows[0], "trade_date": calendar[2], "ts_code": "600105.SH",
        "excluded": True,
        "exclude_reasons": "filter_dispersion_broad_u_concept_count_ge_3",
        "rank_in_day": None, "is_top2": False, "filter_overheat": False,
        "filter_dispersion": True,
    })
    return pd.DataFrame(rows)


def build_day_map(calendar: list[str]) -> dict:
    day_map = {}
    day_map[("20250102", "600000.SH")] = price(11.0, 11.0, 11.0)
    day_map[("20250103", "600001.SH")] = price(10.0, 10.5, 10.5)
    day_map[("20250104", "600001.SH")] = price(10.0, 10.5, 10.8)
    stop_d2 = {"600002.SH": "20250105", "600003.SH": "20250106",
               "600004.SH": "20250107"}
    for sig, d1 in (("600002.SH", "20250104"), ("600003.SH", "20250105"),
                    ("600004.SH", "20250106")):
        day_map[(d1, sig)] = price(10.0, 9.5, 9.5)
        day_map[(stop_d2[sig], sig)] = price(10.0, 10.5, 10.7)
    for j in range(5, 10):
        code = f"600{j:03d}.SH"
        d1, d2 = calendar[j + 1], calendar[j + 2]
        day_map[(d1, code)] = price(10.0, 10.5, 10.5)
        day_map[(d2, code)] = price(10.0, 10.5, 10.7)
    day_map[("20250112", "600010.SH")] = price(10.0, 10.5, 10.5)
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


class VerifyWalkForwardDryRunTests(unittest.TestCase):
    def setUp(self):
        self._run = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_run_", dir=RUNTIME_ROOT / "reports"
        ))
        self._cand = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_cand_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._run, 0o700)
        os.chmod(self._cand, 0o700)
        self._calendar = calendar_days(12)
        self._contract = copy.deepcopy(load_contract())
        self._cands = build_cands(self._calendar)
        self._day_map = build_day_map(self._calendar)

    def tearDown(self):
        shutil.rmtree(self._run, ignore_errors=True)
        shutil.rmtree(self._cand, ignore_errors=True)

    def write_contract(self) -> Path:
        path = self._run / "walk_forward_v1_test.json"
        path.write_text(json.dumps(self._contract, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def build_fixture(self, use_market_state_skip: bool = False) -> dict:
        """镜像 run_walk_forward_v1_4_dry_run 主流程生成全部产物。"""
        calendar = self._calendar
        cands = self._cands
        day_map = self._day_map
        contract = self._contract
        eligible = cands[~cands["excluded"]].reset_index(drop=True)
        mother = mother_signal_returns(eligible, day_map, calendar, contract)
        survey = build_pool_survey(cands, day_map, calendar, mother, contract)
        main_cands = cands[
            (~cands["excluded"]) & cands["is_top2"]
            & (cands["rank_in_day"] == 1)
        ].reset_index(drop=True)
        index_frame = pd.DataFrame({
            "ts_code": ["000001.SH"] * len(calendar),
            "trade_date": calendar,
            "pct_chg": index_pcts(calendar),
        })
        cum20 = sh_cum20_map(index_frame, calendar)
        trades, equity_rows = simulate_main_account(
            main_cands, day_map, calendar, contract,
            **({"sh_cum20": cum20} if use_market_state_skip else {}),
        )
        executable_trades = [t for t in trades if t["executable"]]
        window_rows = rolling_windows(
            cands, eligible, mother, trades, calendar, contract
        )
        group_rows = group_performance(
            executable_trades, eligible, cum20, contract
        )
        mother_returns = [
            float(value["mother_net_return"]) for value in mother.values()
            if value.get("mother_net_return") is not None
        ]
        mother_stats = {
            "n": len(mother_returns),
            "mean": _mean(mother_returns),
            "median": _median(mother_returns),
            "p10": _quantile(mother_returns, 0.10),
        }
        gate_rows = compute_gates(
            executable_trades, trades, equity_rows, mother_stats,
            group_rows, contract,
        )
        calmar = calmar_ratio(equity_rows)
        return {
            "survey": survey, "trades": trades, "equity_rows": equity_rows,
            "window_rows": window_rows, "group_rows": group_rows,
            "gate_rows": gate_rows, "mother_stats": mother_stats,
            "calmar": calmar, "eligible": eligible, "cands": cands,
            "cum20": cum20,
        }

    def write_candidates_input(self, contract: dict) -> dict:
        cand_dir = self._cand
        manifest = {
            "mode": "first_board_scoring_v1_4_report",
            "status": "complete",
            "schema_version": 1,
            "start_date": self._calendar[0],
            "end_date": self._calendar[-1],
            "git_commit": FROZEN_CANDIDATE_COMMIT,
            "git_dirty": False,
        }
        manifest_path = cand_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        return {
            "dir": f"reports/{self._cand.name}",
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

    def build_valid_run(self, use_market_state_skip: bool = False) -> Path:
        fixture = self.build_fixture(
            use_market_state_skip=use_market_state_skip
        )
        contract = self._contract
        candidates = self.write_candidates_input(contract)
        contract["frozen_binding"]["candidates_manifest_sha256"] = \
            candidates["sha256"]
        outputs = contract["outputs"]
        files = [
            ("pool_survey.csv.gz", outputs["pool_survey"], fixture["survey"]),
            ("survey_summary.csv.gz", outputs["survey_summary"],
             build_survey_summary(fixture["cands"], fixture["eligible"])),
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
        counts = {
            "event_rows": len(fixture["survey"]),
            "eligible": int(len(fixture["eligible"])),
            "top2": int(fixture["eligible"]["is_top2"].sum()),
            "main_trades": len(fixture["trades"]),
            "executable_trades": len([
                t for t in fixture["trades"] if t["executable"]
            ]),
            "one_word_up_unbuyable": sum(
                t["one_word_limit_up_unbuyable"] for t in fixture["trades"]
            ),
            "no_d1_price": sum(t["no_d1_price"] for t in fixture["trades"]),
            "held_over": sum(t["held_over"] for t in fixture["trades"]),
            "lockout_skipped": sum(
                t["circuit_breaker_skip"] for t in fixture["trades"]
            ),
            "market_state_skip": sum(
                t["market_state_skip"] for t in fixture["trades"]
            ),
            "mother_executable": fixture["mother_stats"]["n"],
            "rolling_windows": len(fixture["window_rows"]),
        }
        survey = fixture["survey"]
        quality = {
            "d1_price_missing": int((~survey["has_d1_price"]).sum()),
            "d1_price_missing_rate": round(
                float((~survey["has_d1_price"]).mean()), 6
            ),
            "auction_gap_missing_eligible": int(
                (fixture["eligible"]["d1_gap_pct"] == "").sum()
            ),
        }
        audit = {
            "mode": "walk_forward_v1_4_report",
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "current_commit": "b" * 40,
            "git_dirty": False,
            "script": "scripts/run_walk_forward_v1_4_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "run_walk_forward_v1_4_dry_run.py"
            ),
            "core": "scripts/walk_forward_v1_4.py",
            "core_sha256": sha256(SCRIPTS_DIR / "walk_forward_v1_4.py"),
            "contract": "schemas/walk_forward_v1_4.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "walk_forward_v1_4.json"
            ),
            "candidates_dir": candidates["dir"],
            "candidates_manifest_sha256": candidates["sha256"],
            "database": {
                "actual_database": "stock_db", "user": "postgres",
                "transaction_read_only": "on", "database_writes": 0,
            },
            "window": {
                "start_date": start_date, "end_date": end_date,
                "n_trading_days": len(self._calendar),
                "d2_end_date": end_date,
            },
            "assumptions": {
                "buy_price_proxy": "d1_open",
                "stop_anchor_proxy": "d1_open",
                "stop_fill": "min(trigger*(1-slippage), d1_low)",
                "cost_bps": contract["execution"]["cost_bps"],
                "sleeves": contract["execution"]["sleeves"],
                "equity_mark": "open positions marked to close, cost at exit",
            },
            "counts": counts,
            "data_quality": quality,
            "benchmarks": {
                "mother": fixture["mother_stats"],
                "legacy_track_a": {"available": False,
                                  "reason": "no_rows_in_range"},
                "index": [],
                "calmar": fixture["calmar"],
            },
            "gates": fixture["gate_rows"],
        }
        audit_path = self._run / "audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)

        manifest = {
            "mode": "walk_forward_v1_4_report",
            "status": "complete",
            "start_date": start_date,
            "end_date": end_date,
            "generated_at": "2026-08-09T23:35:16",
            "git_commit": "b" * 40,
            "git_dirty": False,
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "script": "scripts/run_walk_forward_v1_4_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "run_walk_forward_v1_4_dry_run.py"
            ),
            "core": "scripts/walk_forward_v1_4.py",
            "core_sha256": sha256(SCRIPTS_DIR / "walk_forward_v1_4.py"),
            "contract": "schemas/walk_forward_v1_4.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "walk_forward_v1_4.json"
            ),
            "inputs": {
                "candidates_dir": candidates["dir"],
                "candidates_manifest_sha256": candidates["sha256"],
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
            frame["row_hash"] = verify_module.rebuild_row_hash(
                frame, hash_columns,
                verify_module.BOOL_CSV_COLUMNS.get(filename, set()),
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
        self.assertEqual(result["eligible"], 12)
        self.assertEqual(result["top2"], 12)
        self.assertEqual(result["main_trades"], 12)
        self.assertEqual(result["executable"], 4)
        self.assertEqual(result["mother_executable"], 9)
        self.assertEqual(result["trade_dates"], 12)
        self.assertEqual(result["per_file"]["trades.csv.gz"], (12, 12))
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_valid_run_with_market_state_skip_passes(self):
        # 市场状态 up 日（cum20=2.5）候选被跳过恰好 1 条（600002.SH 止损单）。
        # 该止损被空仓纪律吸收后连续止损只累计 2 次，熔断不再触发，
        # 600005–600009 恢复可成交：executable 4→8（skip 不记入熔断计数）。
        run_dir = self.build_valid_run(use_market_state_skip=True)
        result = verify_module.verify_run_dir(
            run_dir, check_environment=False
        )
        trades = self.read_file("trades.csv.gz")
        self.assertEqual(int((trades["market_state_skip"] == "True").sum()), 1)
        skipped = trades[trades["market_state_skip"] == "True"]
        self.assertEqual(skipped["skipped_reason"].tolist(), ["market_state_up"])
        self.assertEqual(skipped["executable"].tolist(), ["False"])
        self.assertEqual(skipped["circuit_breaker_skip"].tolist(), ["False"])
        self.assertEqual(result["main_trades"], 12)
        self.assertEqual(result["executable"], 8)
        self.assertEqual(result["eligible"], 12)
        self.assertEqual(result["trade_dates"], 12)

    def test_rejects_mskip_invariant_violation(self):
        run_dir = self.build_valid_run(use_market_state_skip=True)
        frame = self.read_file("trades.csv.gz")
        mskip = frame["market_state_skip"] == "True"
        self.assertTrue(mskip.any())
        frame.loc[mskip, "executable"] = "True"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_tampered_csv(self):
        run_dir = self.build_valid_run()
        with (run_dir / "trades.csv.gz").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(RuntimeError, "产物文件哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_row_hash_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("equity.csv.gz")
        frame.loc[0, "sleeve0_value"] = "0.99"
        self.rebuild_file("equity.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_duplicate_keys(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        first = frame.iloc[0].copy()
        frame.loc[1, "trade_date"] = first["trade_date"]
        frame.loc[1, "ts_code"] = first["ts_code"]
        path = run_dir / "trades.csv.gz"
        columns = self._contract["outputs"]["trades"]["output_columns"]
        hash_columns = [c for c in columns if c != "row_hash"]
        frame["row_hash"] = verify_module.rebuild_row_hash(
            frame, hash_columns,
            verify_module.BOOL_CSV_COLUMNS["trades.csv.gz"],
        )
        with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False)
        os.chmod(path, 0o600)
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["outputs"]["trades.csv.gz"]["sha256"] = sha256(path)
        self.write_manifest(manifest)
        with self.assertRaisesRegex(RuntimeError, "业务键唯一数与 manifest 不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_trade_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        stop = frame["exit_reason"] == "stop_loss"
        frame.loc[stop, "exit_price"] = "9.6"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_held_over_d2_limit_down_is_valid(self):
        # v1.4 数据真实触发：D+2 一字跌停 → held_over + d2_one_word_limit_down，
        # 与 D+1 买入日一字跌停标志 one_word_limit_down_unsellable 无关。
        self.assertIn(
            "d2_one_word_limit_down", verify_module.VALID_EXIT_REASONS
        )
        self.assertIn("held_over_no_price", verify_module.VALID_EXIT_REASONS)
        frame = pd.DataFrame([
            {
                "trade_date": "20250101", "ts_code": "600000.SH",
                "sleeve": "0", "d1_trade_date": "20250102",
                "d1_open": "10.0", "d1_low": "9.9",
                "entry_price": "10.0", "stop_trigger_price": "9.7",
                "exit_date": "20250103", "exit_price": "",
                "exit_reason": "d2_one_word_limit_down",
                "gross_return": "", "net_return": "",
                "one_word_limit_up_unbuyable": "False",
                "one_word_limit_down_unsellable": "False",
                "no_d1_price": "False",
                "corporate_action_unresolved": "False",
                "held_over": "True", "executable": "False",
                "circuit_breaker_skip": "False",
                "market_state_skip": "False", "skipped_reason": "",
            },
            {
                "trade_date": "20250101", "ts_code": "600001.SH",
                "sleeve": "", "d1_trade_date": "",
                "d1_open": "", "d1_low": "", "entry_price": "",
                "stop_trigger_price": "", "exit_date": "",
                "exit_price": "", "exit_reason": "",
                "gross_return": "", "net_return": "",
                "one_word_limit_up_unbuyable": "False",
                "one_word_limit_down_unsellable": "False",
                "no_d1_price": "True",
                "corporate_action_unresolved": "False",
                "held_over": "False", "executable": "False",
                "circuit_breaker_skip": "False",
                "market_state_skip": "False", "skipped_reason": "",
            },
        ])
        self.assertEqual(verify_module.check_trades(frame, self._contract), 0)

    def test_rejects_equity_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("equity.csv.gz")
        frame.loc[5, "daily_return"] = "-0.05"
        self.rebuild_file("equity.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "equity 净值不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_equity_drawdown_rounding_tolerance(self):
        # 构建器 drawdown 用未舍入 equity 序列计算，验收器用 CSV 舍入值复算；
        # 允许 1e-5 量级舍入差异（20260527 真实触发：差 1.03e-06）。
        frame = pd.DataFrame([
            {"trade_date": "20250101", "sleeve0_value": "1.0",
             "sleeve1_value": "1.0", "account_equity": "1.0",
             "daily_return": "0.0", "drawdown": "0.0",
             "n_open_positions": "0", "circuit_breaker_active": "False",
             "circuit_breaker_reason": ""},
            {"trade_date": "20250102", "sleeve0_value": "0.8",
             "sleeve1_value": "0.8", "account_equity": "0.8",
             "daily_return": "-0.2", "drawdown": "-0.2",
             "n_open_positions": "0", "circuit_breaker_active": "False",
             "circuit_breaker_reason": ""},
            {"trade_date": "20250103", "sleeve0_value": "0.5",
             "sleeve1_value": "0.5", "account_equity": "0.5",
             "daily_return": "-0.375", "drawdown": "-0.500002",
             "n_open_positions": "0", "circuit_breaker_active": "False",
             "circuit_breaker_reason": ""},
        ])
        self.assertEqual(verify_module.check_equity(frame, self._contract), 0)

    def test_rejects_group_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("group_performance.csv.gz")
        frame.loc[0, "sum_net"] = "9.9"
        self.rebuild_file("group_performance.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "分组绩效复算不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_gate_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("gates.csv.gz")
        frame.loc[frame["gate_id"] == "g6_actual_vs_theoretical", "passed"] = \
            "False"
        self.rebuild_file("gates.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "门禁 g6_actual_vs_theoretical"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_audit_count_mismatch(self):
        run_dir = self.build_valid_run()
        audit_path = run_dir / "audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["counts"]["eligible"] = 99
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["audit_sha256"] = sha256(audit_path)
        self.write_manifest(manifest)
        with self.assertRaisesRegex(RuntimeError, "audit counts.eligible"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_db_write_declared(self):
        run_dir = self.build_valid_run()
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["database_writes"] = 1
        self.write_manifest(manifest)
        with self.assertRaisesRegex(RuntimeError, "manifest 声明了数据库写入"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_candidates_manifest_tamper(self):
        run_dir = self.build_valid_run()
        cand_manifest = self._cand / "manifest.json"
        payload = json.loads(cand_manifest.read_text(encoding="utf-8"))
        payload["git_commit"] = "0" * 40
        cand_manifest.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(cand_manifest, 0o600)
        with self.assertRaisesRegex(RuntimeError, "候选清单 SHA-256"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_filter_reason_invariant(self):
        # v1.4 过滤不变量：过滤行 exclude_reasons 必须含契约 reason
        run_dir = self.build_valid_run()
        frame = self.read_file("pool_survey.csv.gz")
        filtered = frame["filter_overheat"] == "True"
        self.assertTrue(filtered.any())
        frame.loc[filtered, "exclude_reasons"] = "st_excluded"
        self.rebuild_file("pool_survey.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "pool_survey 业务不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)


if __name__ == "__main__":
    unittest.main()
