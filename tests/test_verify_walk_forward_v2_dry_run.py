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

import verify_walk_forward_v2_dry_run as verify_module  # noqa: E402
from limit_list_d_publication import sha256  # noqa: E402
from run_walk_forward_v2_dry_run import (  # noqa: E402
    build_pool_survey,
    build_survey_summary,
    sh_cum20_map,
    write_csv_gz,
)
from runtime import PROJECT_ROOT as RUNTIME_ROOT  # noqa: E402
from walk_forward import group_performance  # noqa: E402
from walk_forward_v2 import (  # noqa: E402
    LINE_LAYERS,
    compute_gates_v2,
    hypothesis_lines_stats,
    load_contract,
    rolling_windows,
    simulate_line,
    v2_mother_map,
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


def cand(layer: str, trade_date: str, ts_code: str, amount: float = 30.0,
         theme: bool = False, height_gap: float = 5.0,
         excluded: bool = False, rank: float | None = 1.0,
         is_top2: bool = True, reason: str = "",
         primary_source: str = "limit_list_d",
         source_gap: bool = False) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "excluded": excluded, "is_top2": is_top2,
        "rank_in_day": rank, "amount_yi": amount,
        "max_is_top3_u_member": theme, "height_gap": height_gap,
        "circ_mv_yi": 50.0, "total_score": float("nan"),
        "d1_gap_pct": 1.5, "d1_pct_chg": 2.0,
        "primary_source": primary_source, "event_conflict": False,
        "source_gap": source_gap, "board_streak": 1.0,
        "ll_first_time": 95000.0,
        "ll_open_times": 1.0, "limit_amount_ratio": 0.5, "vol_ratio": 3.0,
        "turnover_rate": 10.0, "prev_first_board_count": 5.0,
        "broken_rate": 0.2, "max_board_height": 3.0, "promotion_rate": 0.4,
        "sh_index_pct": 0.05, "market_amount_yi": 15000.0,
        "u_concept_count": 3.0, "broad_u_concept_count": 2.0,
        "max_u_member_count": 8.0, "max_u_market_share": 0.1,
        "theme_leader": False, "theme_diffusion_ge3": False,
        "d1_auction_amount": 50000000.0, "missing_reason": "",
        "exclude_reasons": reason,
    }


def build_cands(calendar: list[str]) -> pd.DataFrame:
    """每层 5 个可成交候选（rank=1/top2）+ 2 个排除行；L1 前两日题材命中、
    L2 前两日 height_gap<=2（H3/H4 描述线各有 2 笔成交）。"""
    rows: list[dict] = []
    for layer, code_prefix in (("L1", "6001"), ("L2", "6002"), ("L3", "6003")):
        for i in range(5):
            theme = layer == "L1" and i in (0, 2)
            gap = 1.0 if (layer == "L2" and i in (0, 2)) else 5.0
            rows.append(cand(
                layer, calendar[i], f"{code_prefix}{i:02d}.SH",
                amount=30.0 + i, theme=theme, height_gap=gap,
            ))
        rows.append(cand(
            layer, calendar[5], f"{code_prefix}90.SH", excluded=True,
            rank=None, is_top2=False, reason="st_excluded",
            primary_source="kpl_list_unconfirmed", source_gap=True,
        ))
        rows.append(cand(
            layer, calendar[6], f"{code_prefix}91.SH", excluded=True,
            rank=None, is_top2=False, reason="amount_below_5_yi",
        ))
    return pd.DataFrame(rows)


def build_day_map(calendar: list[str]) -> dict:
    day_map: dict[tuple[str, str], dict] = {}
    for layer, code_prefix in (("L1", "6001"), ("L2", "6002"), ("L3", "6003")):
        for i in range(5):
            code = f"{code_prefix}{i:02d}.SH"
            d1, d2 = calendar[i + 1], calendar[i + 2]
            day_map[(d1, code)] = price(10.0, 9.9, 10.2)
            day_map[(d2, code)] = price(10.5, 10.3, 11.0)
    # L1 首日候选 D+1 一字跌停入口（V1_REPORT_DESIGN §执行层：顺延至 D+2 收盘
    # 卖出 = 可成交，one_word_limit_down_unsellable 仅作入口标记）
    day_map[(calendar[1], "600101.SH")] = price(9.0, 9.0, 9.0)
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


class VerifyWalkForwardV2DryRunTests(unittest.TestCase):
    def setUp(self):
        self._run = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_v2_run_", dir=RUNTIME_ROOT / "reports"
        ))
        self._cand = Path(tempfile.mkdtemp(
            prefix="verify_walk_forward_v2_cand_", dir=RUNTIME_ROOT / "reports"
        ))
        os.chmod(self._run, 0o700)
        os.chmod(self._cand, 0o700)
        self._calendar = calendar_days(7)
        self._contract = copy.deepcopy(load_contract())
        self._cands = build_cands(self._calendar)
        self._day_map = build_day_map(self._calendar)

    def tearDown(self):
        shutil.rmtree(self._run, ignore_errors=True)
        shutil.rmtree(self._cand, ignore_errors=True)

    def write_contract(self) -> Path:
        path = self._run / "walk_forward_v2_test.json"
        path.write_text(json.dumps(self._contract, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def build_fixture(self) -> dict:
        """镜像 run_walk_forward_v2_dry_run 主流程生成全部产物。"""
        calendar = self._calendar
        cands = self._cands
        day_map = self._day_map
        contract = self._contract
        eligible = cands[~cands["excluded"]].reset_index(drop=True)
        mother = v2_mother_map(eligible, contract)
        survey = build_pool_survey(cands, day_map, calendar, mother, contract)
        index_frame = pd.DataFrame({
            "ts_code": ["000001.SH"] * len(calendar),
            "trade_date": calendar,
            "pct_chg": [0.05] * len(calendar),
        })
        cum20 = sh_cum20_map(index_frame, calendar)

        trades_all: list[dict] = []
        equity_all: list[dict] = []
        trades_by_line: dict[str, list[dict]] = {}
        equity_by_line: dict[str, list[dict]] = {}
        gates_by_layer: dict[str, list[dict]] = {}
        window_by_layer: dict[str, list[dict]] = {}
        group_by_layer: dict[str, list[dict]] = {}
        mother_stats_by_layer: dict[str, dict] = {}
        executable_by_layer: dict[str, int] = {}
        for layer in ("L1", "L2", "L3"):
            layer_trades, layer_equity = simulate_line(
                cands, "baseline", day_map, calendar, contract, cum20,
                layer=layer,
            )
            trades_all.extend(layer_trades)
            equity_all.extend(layer_equity)
            trades_by_line["baseline"] = (
                trades_by_line.get("baseline", []) + layer_trades
            )
            equity_by_line["baseline"] = (
                equity_by_line.get("baseline", []) + layer_equity
            )
            executable = [t for t in layer_trades if t["executable"]]
            executable_by_layer[layer] = len(executable)
            layer_eligible = eligible[eligible["layer"] == layer]
            layer_keys = set(zip(
                layer_eligible["trade_date"], layer_eligible["ts_code"]
            ))
            layer_mother = {
                key: value for key, value in mother.items()
                if key in layer_keys
            }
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
            window_by_layer[layer] = rolling_windows(
                cands, layer_eligible, layer_mother, layer_trades,
                calendar, contract, layer,
            )
            group_by_layer[layer] = group_performance(
                executable, layer_eligible, cum20, contract,
            )
            gates_by_layer[layer] = compute_gates_v2(
                executable, layer_trades, layer_equity,
                mother_stats_by_layer[layer], group_by_layer[layer], contract,
            )
        for line in ("h3", "h4"):
            layer = LINE_LAYERS[line]
            line_trades, line_equity = simulate_line(
                cands, line, day_map, calendar, contract, cum20,
                layer=layer,
            )
            trades_all.extend(line_trades)
            equity_all.extend(line_equity)
            trades_by_line[line] = line_trades
            equity_by_line[line] = line_equity
        hypothesis_lines = hypothesis_lines_stats(
            trades_by_line, equity_by_line, contract,
        )
        return {
            "cands": cands,
            "eligible": eligible,
            "survey": survey,
            "trades": trades_all,
            "equity_rows": equity_all,
            "window_rows": [
                row for layer in ("L1", "L2", "L3")
                for row in window_by_layer[layer]
            ],
            "group_rows": [
                {"layer": layer, **row}
                for layer in ("L1", "L2", "L3")
                for row in group_by_layer[layer]
            ],
            "gate_rows": [
                {"layer": layer, **row}
                for layer in ("L1", "L2", "L3")
                for row in gates_by_layer[layer]
            ],
            "hypothesis_lines": hypothesis_lines,
            "mother_stats": mother_stats_by_layer,
            "executable_by_layer": executable_by_layer,
            "trades_by_line": trades_by_line,
            "cum20": cum20,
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

    def build_valid_run(self) -> Path:
        fixture = self.build_fixture()
        contract = self._contract
        candidates = self.write_candidates_input()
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
        for layer in ("L1", "L2", "L3"):
            eligible_layer = fixture["eligible"]
            by_layer[layer] = {
                "eligible": int(
                    (eligible_layer["layer"] == layer).sum()
                ),
                "top2": int(
                    eligible_layer.loc[
                        eligible_layer["layer"] == layer, "is_top2"
                    ].sum()
                ),
                "main_trades": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer and t.get("line") == "baseline"
                )),
                "executable_trades": fixture["executable_by_layer"][layer],
                "one_word_up_unbuyable": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer
                    and t.get("line") == "baseline"
                    and t.get("one_word_limit_up_unbuyable")
                )),
                "market_state_skip": int(sum(
                    1 for t in fixture["trades"]
                    if t.get("layer") == layer
                    and t.get("line") == "baseline"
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
                "layer": LINE_LAYERS[line] or "all",
                "trades": len(fixture["trades_by_line"].get(line, [])),
                "executable": sum(
                    1 for t in fixture["trades_by_line"].get(line, [])
                    if t["executable"]
                ),
            }
            for line in ("baseline", "h3", "h4")
        }
        counts = {
            "event_rows": int(len(fixture["survey"])),
            "by_layer": by_layer,
            "lines": lines,
        }
        survey = fixture["survey"]
        quality = {
            "d1_price_missing": int((~survey["has_d1_price"]).sum()),
            "d1_price_missing_rate": round(
                float((~survey["has_d1_price"]).mean()), 6
            ),
            "mother_return_available": int(
                survey["mother_net_return"].notna().sum()
            ),
        }
        calmar_by_layer = {}
        for layer in ("L1", "L2", "L3"):
            layer_equity = [
                row for row in fixture["equity_rows"]
                if row.get("layer") == layer and row.get("line") == "baseline"
            ]
            calmar_by_layer[layer] = _calmar(layer_equity)
        audit = {
            "mode": "walk_forward_v2_report",
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "current_commit": "b" * 40,
            "git_dirty": False,
            "script": "scripts/run_walk_forward_v2_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "run_walk_forward_v2_dry_run.py"
            ),
            "core": "scripts/walk_forward_v2.py",
            "core_sha256": sha256(SCRIPTS_DIR / "walk_forward_v2.py"),
            "contract": "schemas/walk_forward_v2.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "walk_forward_v2.json"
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
                "mother_return_source": "v2 csv d1_gap_pct/d1_pct_chg 合成"
                                       "（扣 20bp）",
            },
            "counts": counts,
            "data_quality": quality,
            "benchmarks": {
                "index": [],
                "calmar_by_layer": calmar_by_layer,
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
            "mode": "walk_forward_v2_report",
            "status": "complete",
            "start_date": start_date,
            "end_date": end_date,
            "generated_at": "2026-08-14T12:00:00",
            "git_commit": "b" * 40,
            "git_dirty": False,
            "frozen_commit": FROZEN_CANDIDATE_COMMIT,
            "script": "scripts/run_walk_forward_v2_dry_run.py",
            "script_sha256": sha256(
                SCRIPTS_DIR / "run_walk_forward_v2_dry_run.py"
            ),
            "core": "scripts/walk_forward_v2.py",
            "core_sha256": sha256(SCRIPTS_DIR / "walk_forward_v2.py"),
            "contract": "schemas/walk_forward_v2.json",
            "contract_sha256": sha256(
                PROJECT_ROOT / "schemas" / "walk_forward_v2.json"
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
            bool_columns = verify_module.BOOL_CSV_COLUMNS.get(filename, set()) \
                | verify_module.TRI_STATE_COLUMNS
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
        self.assertEqual(result["eligible"], 15)
        self.assertEqual(result["top2"], 15)
        self.assertEqual(result["main_trades"], 15)
        self.assertEqual(result["executable"], 15)
        self.assertEqual(result["by_layer"],
                         {"L1": 5, "L2": 5, "L3": 5})
        self.assertEqual(result["trade_dates"], 7)
        self.assertEqual(result["per_file"]["trades.csv.gz"], (19, 19))
        self.assertRegex(result["manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_rejects_row_hash_tamper(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("trades.csv.gz")
        frame.loc[0, "row_hash"] = "0" * 64
        self.rebuild_file("trades.csv.gz", frame, rehash=False)
        with self.assertRaisesRegex(RuntimeError, "逐行哈希不一致"):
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
        frame.loc[0, "line"] = "h3"
        self.rebuild_file("trades.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "trades 撮合/熔断不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_equity_invariant_violation(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("equity.csv.gz")
        frame.loc[5, "daily_return"] = "-0.05"
        self.rebuild_file("equity.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "equity 净值不变量不合规"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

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

    def test_rejects_hypothesis_mismatch(self):
        run_dir = self.build_valid_run()
        frame = self.read_file("hypothesis_lines.csv.gz")
        frame.loc[frame["line"] == "h3", "mean_net"] = "9.9"
        self.rebuild_file("hypothesis_lines.csv.gz", frame)
        with self.assertRaisesRegex(RuntimeError, "hypothesis_lines 复算不一致"):
            verify_module.verify_run_dir(run_dir, check_environment=False)

    def test_rejects_audit_count_mismatch(self):
        run_dir = self.build_valid_run()
        audit_path = run_dir / "audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["counts"]["by_layer"]["L1"]["eligible"] = 99
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.chmod(audit_path, 0o600)
        manifest_path = run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["audit_sha256"] = sha256(audit_path)
        self.write_manifest(manifest)
        with self.assertRaisesRegex(
                RuntimeError, "audit counts.by_layer.L1.eligible"):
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


def _calmar(equity_rows: list[dict]) -> dict:
    if not equity_rows:
        return {"available": False, "reason": "no_equity"}
    values = [float(row["account_equity"]) for row in equity_rows]
    total_return = values[-1] / values[0] - 1.0 if values[0] else None
    max_drawdown = min(float(row["drawdown"]) for row in equity_rows)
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


if __name__ == "__main__":
    unittest.main()
