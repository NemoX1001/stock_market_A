import json
import math
import os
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

from run_walk_forward_v2_dry_run import (  # noqa: E402
    build_pool_survey,
    write_csv_gz,
)
from walk_forward import (  # noqa: E402
    calmar_ratio,
    group_performance,
    hash_series,
    index_benchmark,
    market_state,
    one_word_limit_down,
    one_word_limit_up,
    unresolved_corporate_action,
)
from walk_forward_v2 import (  # noqa: E402
    CONTRACT_PATH,
    LAYERS,
    LINE_LAYERS,
    _safe_spearman,
    compute_gates_v2,
    hypothesis_lines_stats,
    line_candidates,
    load_contract,
    rank_line_candidates,
    rolling_windows,
    simulate_line,
    v2_mother_map,
)


def contract() -> dict:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return data


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def price(open_: float, low: float, close: float, up_limit: float = 11.0,
          down_limit: float = 9.0, adj: float = 1.0,
          high: float | None = None, pre_close: float | None = None) -> dict:
    return {
        "open": open_, "high": high if high is not None else open_,
        "low": low, "close": close,
        "pre_close": pre_close, "up_limit": up_limit,
        "down_limit": down_limit, "adj_factor": adj,
    }


def cand(layer: str, trade_date: str, ts_code: str = "600001.SH",
         amount: float = 30.0, theme: bool = False,
         height_gap: float = 5.0, excluded: bool = False,
         rank: float = 1.0, is_top2: bool = True) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "excluded": excluded, "is_top2": is_top2,
        "rank_in_day": rank, "amount_yi": amount,
        "max_is_top3_u_member": theme, "height_gap": height_gap,
        "circ_mv_yi": 50.0, "total_score": float("nan"),
        "d1_gap_pct": 1.5, "d1_pct_chg": 2.0,
        "primary_source": "limit_list_d", "event_conflict": False,
        "source_gap": False, "board_streak": 1.0, "ll_first_time": 95000.0,
        "ll_open_times": 1.0, "limit_amount_ratio": 0.5, "vol_ratio": 3.0,
        "turnover_rate": 10.0, "prev_first_board_count": 5.0,
        "broken_rate": 0.2, "max_board_height": 3.0, "promotion_rate": 0.4,
        "sh_index_pct": 0.5, "market_amount_yi": 15000.0,
        "u_concept_count": 3.0, "broad_u_concept_count": 2.0,
        "max_u_member_count": 8.0, "max_u_market_share": 0.1,
        "theme_leader": False, "theme_diffusion_ge3": False,
        "d1_auction_amount": 50000000.0, "missing_reason": "",
        "exclude_reasons": "",
    }


class ContractAndHashTests(unittest.TestCase):
    def test_contract_load(self):
        data = contract()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["execution"]["sleeves"], 2)
        self.assertEqual(data["execution"]["cost_bps"], 20.0)
        self.assertEqual(data["execution"]["market_state_skip"], ["up"])
        self.assertEqual(data["window"]["length_trading_days"], 60)
        self.assertEqual(data["window"]["step_trading_days"], 20)
        self.assertEqual(data["frozen_binding"]["candidate_builder_commit"],
                         "99cc8b86122609149fbb7a96feb742f1094bb160")
        self.assertEqual(data["lines"]["h3"]["layer"], "L1")
        self.assertEqual(data["lines"]["h4"]["layer"], "L2")
        self.assertFalse(data["lines"]["h3"]["gate"])
        self.assertFalse(data["lines"]["h4"]["gate"])

    def test_line_layer_registry(self):
        self.assertEqual(LINE_LAYERS, {"baseline": None, "h3": "L1", "h4": "L2"})
        self.assertEqual(LAYERS, ("L1", "L2", "L3"))

    def test_hash_series_determinism(self):
        frame = pd.DataFrame({
            "a": [0.5, 123.4567890123, math.nan, None],
            "b": [True, False, True, False],
            "c": ["x", "y", "", "z"],
        })
        values = hash_series(frame, ["a", "b", "c"]).tolist()
        self.assertEqual(len(values), 4)
        self.assertEqual(hash_series(frame, ["a", "b", "c"]).tolist(), values)

    def test_one_word_limits_and_corporate_action(self):
        self.assertTrue(one_word_limit_up(
            price(11.0, 11.0, 11.0, up_limit=11.0), 0.01))
        self.assertFalse(one_word_limit_up(
            price(11.0, 10.5, 10.8, up_limit=11.0), 0.01))
        self.assertTrue(one_word_limit_down(
            price(9.0, 9.0, 9.0, down_limit=9.0), 0.01))
        d1 = price(10.0, 9.9, 10.1, adj=None)
        d2 = price(10.2, 10.1, 10.3, adj=None)
        self.assertFalse(unresolved_corporate_action(
            d1, dict(d2, pre_close=10.1), 0.005))
        self.assertTrue(unresolved_corporate_action(
            d1, dict(d2, pre_close=9.0), 0.005))


class MotherMapAndLinesTests(unittest.TestCase):
    def setUp(self):
        self.calendar = calendar_days(30)
        self.contract = contract()

    def test_v2_mother_map_synthetic(self):
        eligible = pd.DataFrame([
            {"trade_date": "20250101", "ts_code": "600001.SH",
             "d1_gap_pct": 2.0, "d1_pct_chg": 5.0},
            {"trade_date": "20250102", "ts_code": "600002.SH",
             "d1_gap_pct": "", "d1_pct_chg": 1.0},
        ])
        mother = v2_mother_map(eligible, self.contract)
        self.assertEqual(len(mother), 1)
        value = mother[("20250101", "600001.SH")]["mother_net_return"]
        expected = (1.05 / 1.02) - 1.0 - 0.002
        self.assertAlmostEqual(value, round(expected, 6), places=6)

    def test_line_candidates_layer_restriction(self):
        cands = pd.DataFrame([
            cand("L1", "20250101", "600001.SH", amount=30.0, theme=True,
                 height_gap=1.0),
            cand("L1", "20250101", "600002.SH", amount=20.0, theme=False,
                 height_gap=5.0, rank=2.0),
            cand("L2", "20250101", "600003.SH", amount=90.0, theme=True,
                 height_gap=1.0),
        ])
        base_l1 = line_candidates(cands, "baseline", layer="L1")
        self.assertEqual(base_l1["ts_code"].tolist(), ["600001.SH", "600002.SH"])
        base_l2 = line_candidates(cands, "baseline", layer="L2")
        self.assertEqual(base_l2["ts_code"].tolist(), ["600003.SH"])
        h3 = line_candidates(cands, "h3", layer="L1")
        self.assertEqual(h3["ts_code"].tolist(), ["600001.SH"])
        # h3 只取 L1 层，不混入 L2 的题材股
        self.assertEqual(set(h3["layer"]), {"L1"})
        h4 = line_candidates(cands, "h4", layer="L2")
        self.assertEqual(h4["ts_code"].tolist(), ["600003.SH"])

    def test_rank_line_candidates(self):
        frame = pd.DataFrame([
            {"trade_date": "20250101", "ts_code": "600001.SH",
             "amount_yi": 30.0, "layer": "L1"},
            {"trade_date": "20250101", "ts_code": "600002.SH",
             "amount_yi": 90.0, "layer": "L1"},
        ])
        out = rank_line_candidates(frame)
        self.assertTrue(out["is_top2"].all())
        self.assertEqual(out.loc[0, "ts_code"], "600002.SH")
        self.assertEqual(out["rank_in_day"].tolist(), [1, 2])

    def test_simulate_line_labels_and_independence(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
            ("20250102", "600003.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600003.SH"): price(10.5, 10.3, 11.0),
        }
        cands = pd.DataFrame([
            cand("L1", "20250101", "600001.SH", theme=True, height_gap=1.0),
            cand("L2", "20250101", "600003.SH", theme=True, height_gap=1.0),
        ])
        cum20 = {"20250101": 0.5}
        trades_l1, equity_l1 = simulate_line(
            cands, "baseline", day_map, self.calendar, self.contract,
            cum20, layer="L1",
        )
        trades_l2, equity_l2 = simulate_line(
            cands, "baseline", day_map, self.calendar, self.contract,
            cum20, layer="L2",
        )
        # 每层独立账户，互不串层
        self.assertEqual(len(trades_l1), 1)
        self.assertEqual(len(trades_l2), 1)
        self.assertEqual(trades_l1[0]["layer"], "L1")
        self.assertEqual(trades_l2[0]["layer"], "L2")
        self.assertEqual(trades_l1[0]["line"], "baseline")
        self.assertTrue(trades_l1[0]["executable"])
        self.assertAlmostEqual(trades_l1[0]["net_return"], 0.098, places=6)
        self.assertEqual(equity_l1[0]["layer"], "L1")
        self.assertEqual(equity_l2[0]["layer"], "L2")

        trades_h3, _ = simulate_line(
            cands, "h3", day_map, self.calendar, self.contract,
            cum20, layer="L1",
        )
        self.assertEqual(trades_h3[0]["layer"], "L1")
        self.assertEqual(trades_h3[0]["line"], "h3")
        self.assertTrue(trades_h3[0]["h3_hit"])

    def test_simulate_line_market_state_skip(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        cands = pd.DataFrame([cand("L1", "20250101")])
        trades, equity = simulate_line(
            cands, "baseline", day_map, self.calendar, self.contract,
            {"20250101": 3.0}, layer="L1",
        )
        self.assertEqual(len(trades), 1)
        self.assertTrue(trades[0]["market_state_skip"])
        self.assertEqual(trades[0]["skipped_reason"], "market_state_up")
        self.assertFalse(trades[0]["executable"])
        self.assertAlmostEqual(equity[-1]["account_equity"], 1.0, places=6)

    def test_simulate_line_one_word_limit_down_entry(self):
        """D+1 一字跌停入口：顺延至 D+2 收盘卖出，可成交且保留入口标记。"""
        day_map = {
            ("20250102", "600001.SH"): price(9.0, 9.0, 9.0),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        cands = pd.DataFrame([cand("L1", "20250101")])
        trades, _ = simulate_line(
            cands, "baseline", day_map, self.calendar, self.contract,
            {"20250101": 0.5}, layer="L1",
        )
        self.assertEqual(len(trades), 1)
        self.assertTrue(trades[0]["one_word_limit_down_unsellable"])
        self.assertTrue(trades[0]["executable"])
        self.assertEqual(trades[0]["exit_reason"], "d2_close")

    def test_simulate_line_empty_line_returns_empty(self):
        """空线（无 eligible top2 候选）直接返回空交易/净值，不触发空布尔掩码。"""
        day_map = {
            ("20250102", "600003.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600003.SH"): price(10.5, 10.3, 11.0),
        }
        cands = pd.DataFrame([
            cand("L2", "20250101", "600003.SH", theme=True, height_gap=5.0),
        ])
        trades, equity = simulate_line(
            cands, "h4", day_map, self.calendar, self.contract,
            {"20250101": 0.5}, layer="L2",
        )
        self.assertEqual(trades, [])
        self.assertEqual(equity, [])


class RollingAndGateTests(unittest.TestCase):
    def setUp(self):
        self.contract = contract()

    def test_rolling_windows_per_layer(self):
        calendar = calendar_days(100)
        cands = pd.DataFrame([
            cand("L1", date, f"600{i:03d}.SH", amount=30.0, theme=False)
            for i, date in enumerate(calendar)
        ])
        eligible = cands[~cands["excluded"]].reset_index(drop=True)
        mother = v2_mother_map(eligible, self.contract)
        rows = rolling_windows(
            cands, eligible, mother, [], calendar, self.contract, "L1"
        )
        self.assertEqual(len(rows), 3)  # 100 天 / 60 长 / 20 步 → 3 窗
        self.assertTrue(all(row["layer"] == "L1" for row in rows))
        self.assertEqual(rows[0]["n_trading_days"], 60)
        self.assertEqual(rows[0]["n_top1_executable"], 0)
        self.assertEqual(rows[0]["n_market_state_skipped"], 0)

    def test_safe_spearman(self):
        x = pd.Series([1.0, 2.0, 3.0, 4.0])
        y = pd.Series([2.0, 4.0, 6.0, 8.0])
        self.assertAlmostEqual(_safe_spearman(x, y), 1.0, places=6)
        self.assertIsNone(_safe_spearman(x[:2], y[:2]))
        flat = pd.Series([1.0, 1.0, 1.0])
        self.assertIsNone(_safe_spearman(flat, y[:3]))

    def test_gates_pass_and_fail(self):
        positive = [
            {"net_return": 0.03}, {"net_return": 0.02}, {"net_return": 0.01},
        ]
        negative = [{"net_return": -0.03}, {"net_return": -0.02}]
        equity = [
            {"drawdown": 0.0}, {"drawdown": -0.05},
        ]
        mother = {"p10": -0.03, "n": 100}
        group_rows = [
            {"dim": "month", "group": "202501", "sum_net": 0.05,
             "share_of_total": 0.5},
            {"dim": "month", "group": "202502", "sum_net": 0.05,
             "share_of_total": 0.5},
        ]
        gates_pass = compute_gates_v2(
            positive, positive, equity, mother, group_rows, self.contract
        )
        self.assertTrue(gates_pass[0]["passed"])  # g1
        self.assertTrue(gates_pass[1]["passed"])  # g2
        gates_fail = compute_gates_v2(
            negative, negative, equity, mother, group_rows, self.contract
        )
        self.assertFalse(gates_fail[0]["passed"])
        self.assertEqual(len(gates_pass), 6)
        self.assertTrue(gates_pass[-1]["gate_id"].startswith("g6"))

    def test_gates_csv_requires_layer_column(self):
        """gates 落盘必须带 layer（回归：run 脚本缺契约列 layer）。"""
        positive = [
            {"net_return": 0.03}, {"net_return": 0.02}, {"net_return": 0.01},
        ]
        equity = [
            {"drawdown": 0.0}, {"drawdown": -0.05},
        ]
        mother = {"p10": -0.03, "n": 100}
        group_rows = [
            {"dim": "month", "group": "202501", "sum_net": 0.05,
             "share_of_total": 0.5},
            {"dim": "month", "group": "202502", "sum_net": 0.05,
             "share_of_total": 0.5},
        ]
        gates = compute_gates_v2(
            positive, positive, equity, mother, group_rows, self.contract
        )
        spec = self.contract["outputs"]["gates"]
        bare = pd.DataFrame(gates)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "输出缺少契约列.*layer"):
                write_csv_gz(Path(tmp) / "gates_bare.csv.gz", bare, spec)
            layered = pd.DataFrame([
                {"layer": layer, **row}
                for layer in ("L1", "L2", "L3") for row in gates
            ])
            rows, unique = write_csv_gz(
                Path(tmp) / "gates.csv.gz", layered, spec
            )
        self.assertEqual(rows, 18)
        self.assertEqual(unique, 18)

    def test_hypothesis_lines_stats(self):
        trades_by_line = {
            "baseline": [
                {"trade_date": "20250101", "executable": True,
                 "net_return": 0.01},
                {"trade_date": "20250102", "executable": True,
                 "net_return": 0.02},
            ],
            "h3": [
                {"trade_date": "20250101", "executable": True,
                 "net_return": 0.05},
            ],
            "h4": [],
        }
        equity_by_line = {
            "baseline": [{"account_equity": 1.015, "drawdown": -0.01}],
            "h3": [{"account_equity": 1.05, "drawdown": 0.0}],
            "h4": [],
        }
        rows = hypothesis_lines_stats(
            trades_by_line, equity_by_line, self.contract
        )
        self.assertEqual([row["line"] for row in rows],
                         ["baseline", "h3", "h4"])
        self.assertEqual(rows[0]["layer"], "")
        self.assertEqual(rows[1]["layer"], "L1")
        self.assertEqual(rows[2]["layer"], "L2")
        self.assertIn("min_executable=30", rows[1]["note"])
        self.assertEqual(rows[0]["mean_net"], 0.015)
        self.assertIsNone(rows[2]["mean_net"])

    def test_index_benchmark_and_calmar(self):
        frame = pd.DataFrame({
            "ts_code": ["000001.SH", "000001.SH"],
            "trade_date": ["20250101", "20250102"],
            "pct_chg": [1.0, -1.0],
        })
        result = index_benchmark(frame, "000001.SH", self.contract)
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["total_return"], -0.0001, places=6)
        equity = [
            {"account_equity": 1.0, "drawdown": 0.0},
            {"account_equity": 1.2, "drawdown": 0.0},
            {"account_equity": 0.9, "drawdown": -0.25},
        ]
        calmar = calmar_ratio(equity)
        self.assertTrue(calmar["available"])
        self.assertAlmostEqual(calmar["total_return"], -0.1, places=6)


class BuilderSurveyTests(unittest.TestCase):
    def test_build_pool_survey_columns(self):
        data = contract()
        columns = data["outputs"]["pool_survey"]["output_columns"]
        cands = pd.DataFrame([cand("L1", "20250101")])
        day_map = {
            ("20250102", "600001.SH"): {
                "open": 10.0, "high": 10.3, "low": 9.9, "close": 10.2,
                "pre_close": 9.8, "up_limit": 11.0, "down_limit": 9.0,
                "adj_factor": 1.0,
            },
        }
        survey = build_pool_survey(
            cands, day_map, ["20250101", "20250102", "20250103"],
            {}, data,
        )
        missing = set(columns) - {"row_hash"} - set(survey.columns)
        self.assertEqual(missing, set())
        self.assertEqual(len(survey), 1)
        self.assertEqual(survey.loc[0, "layer"], "L1")
        self.assertTrue(survey.loc[0, "has_d1_price"])
        self.assertIsNone(survey.loc[0, "mother_net_return"])
        self.assertFalse(survey.loc[0, "h3_eligible"])

    def test_write_csv_gz_contract_round_trip(self):
        import gzip
        import tempfile

        data = contract()
        spec = data["outputs"]["hypothesis_lines"]
        frame = pd.DataFrame([{
            "layer": "L1", "line": "h3", "n_candidate_days": 3,
            "n_trades": 2, "n_executable": 1, "mean_net": 0.012345,
            "median_net": None, "sum_net": 0.012345, "win_rate": 1.0,
            "final_equity": 1.05, "max_drawdown": -0.01, "note": "x",
        }])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.csv.gz"
            rows, unique = write_csv_gz(path, frame, spec)
            self.assertEqual(rows, 1)
            self.assertEqual(unique, 1)
            rebuilt = pd.read_csv(
                gzip.open(path, "rt"), dtype=str, keep_default_na=False
            )
            self.assertEqual(rebuilt.columns.tolist(), spec["output_columns"])
            self.assertRegex(rebuilt.loc[0, "row_hash"], r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
