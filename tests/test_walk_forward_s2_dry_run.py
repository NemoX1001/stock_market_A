import json
import math
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from walk_forward_s2 import (  # noqa: E402
    ALL_LINES,
    CONTRACT_PATH,
    DESCRIPTIVE_LINES,
    GATE_LINES,
    LAYERS,
    _adj_pair,
    apply_overheat_filter,
    compute_gates_elastic,
    elastic_stats,
    hypothesis_lines_stats_s2,
    line_candidates,
    load_contract,
    mark_selection,
    s2_mother_map,
    simulate_s2_account,
)


def contract() -> dict:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise AssertionError("契约版本不是 1")
    return data


def calendar_days(n: int, start: str = "20250101") -> list[str]:
    base = datetime.strptime(start, "%Y%m%d")
    return [(base + timedelta(days=i)).strftime("%Y%m%d") for i in range(n)]


def price(open_: float, low: float, close: float, up: float = 11.0,
          down: float = 9.0, adj: float | None = 1.0,
          pre_close: float | None = None) -> dict:
    return {
        "open": open_, "high": max(open_, close), "low": low, "close": close,
        "pre_close": pre_close if pre_close is not None else open_,
        "up_limit": up, "down_limit": down,
        "adj_factor": adj,
    }


def cand(trade_date: str, ts_code: str, layer: str = "L1",
         max_board_height: float = 3.0, excluded: bool = False,
         overheat: bool = False) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "board_streak": "1", "primary_source": "limit_list_d",
        "event_conflict": False, "source_gap": False,
        "ll_first_time": 95000.0, "ll_open_times": 1.0,
        "limit_amount_ratio": 0.5, "amount_yi": 30.0, "vol_ratio": 3.0,
        "circ_mv_yi": 50.0, "turnover_rate": 10.0,
        "prev_first_board_count": 5.0, "broken_rate": 0.2,
        "max_board_height": max_board_height, "promotion_rate": 0.4,
        "sh_index_pct": 0.05, "market_amount_yi": 15000.0,
        "u_concept_count": 3.0, "broad_u_concept_count": 2.0,
        "max_u_member_count": 8.0, "max_u_market_share": 0.1,
        "max_is_top3_u_member": False, "theme_diffusion_ge3": True,
        "height_gap": 5.0, "d1_gap_pct": 1.5, "d1_pct_chg": 2.0,
        "missing_reason": "", "exclude_reasons": "",
        "excluded": excluded, "filter_overheat": overheat,
    }


def frame(rows: list[dict]) -> pd.DataFrame:
    return mark_selection(pd.DataFrame(rows))


class WalkForwardS2Tests(unittest.TestCase):
    def test_contract_load(self):
        data = contract()
        self.assertEqual(data["dataset"], "walk_forward_s2")
        self.assertEqual(data["frozen_binding"]["candidate_builder_commit"],
                         "99cc8b86122609149fbb7a96feb742f1094bb160")
        self.assertIn("e1_mean_positive", data["gates"]["elastic"])

    def test_lines_registry(self):
        self.assertEqual(GATE_LINES, ("main",))
        self.assertEqual(DESCRIPTIVE_LINES, ("no_overheat", "t1_open_exit"))
        self.assertEqual(ALL_LINES, GATE_LINES + DESCRIPTIVE_LINES)

    def test_overheat_filter_day_level(self):
        cal = calendar_days(6)
        rows = [
            cand(cal[1], "600001.SH", max_board_height=8.0),
            cand(cal[1], "600002.SH", max_board_height=8.0),
            cand(cal[2], "600003.SH", max_board_height=3.0),
        ]
        pool, counts = apply_overheat_filter(frame(rows), contract())
        self.assertEqual(counts["overheat_days"], 1)
        self.assertEqual(counts["filter_overheat_rows"], 2)
        self.assertEqual(pool.loc[0, "filter_overheat"], True)
        self.assertEqual(pool.loc[2, "filter_overheat"], False)
        self.assertEqual(pool["excluded"].sum(), 0)

    def test_mark_selection(self):
        out = mark_selection(pd.DataFrame([cand("20250102", "600001.SH")]))
        self.assertEqual(out.loc[0, "rank_in_day"], 1)
        self.assertEqual(out.loc[0, "is_top2"], True)

    def test_line_candidates_split(self):
        cal = calendar_days(4)
        rows = [
            cand(cal[1], "600001.SH", overheat=True),
            cand(cal[2], "600002.SH"),
        ]
        pool = mark_selection(pd.DataFrame(rows))
        main = line_candidates(pool, "main")
        self.assertEqual(len(main), 1)
        self.assertEqual(main.loc[0, "ts_code"], "600002.SH")
        no_overheat = line_candidates(pool, "no_overheat")
        self.assertEqual(len(no_overheat), 2)

    def test_adj_pair_symmetric(self):
        t = price(11.0, 11.0, 11.0, adj=1.5)
        d1 = price(10.5, 10.8, 11.2, adj=1.6)
        adj_t, adj_d1, sym = _adj_pair(t, d1)
        self.assertEqual((adj_t, adj_d1, sym), (1.5, 1.6, False))
        t_raw = price(11.0, 11.0, 11.0, adj=None)
        adj_t, adj_d1, sym = _adj_pair(t_raw, d1)
        self.assertEqual((adj_t, adj_d1, sym), (1.0, 1.0, True))
        d1_bad = price(10.5, 10.8, 11.2, adj=0.0)
        adj_t, adj_d1, sym = _adj_pair(t, d1_bad)
        self.assertEqual((adj_t, adj_d1, sym), (1.0, 1.0, True))

    def _mother(self, rows, day_map, cal):
        elig = pd.DataFrame(rows)
        elig = mark_selection(elig)
        return s2_mother_map(elig, day_map, cal, contract())

    def test_mother_d1_close(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        mother = self._mother(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        record = mother[("20250102", "600001.SH")]
        expected = 11.4 / 11.0 - 1.0 - 0.002
        self.assertAlmostEqual(record["mother_net_return"],
                               round(expected, 6), places=6)
        self.assertEqual(record["no_up_limit"], False)

    def test_mother_stop_loss(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.3, 10.6),
        }
        mother = self._mother(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        record = mother[("20250102", "600001.SH")]
        trigger = 11.0 * 0.97
        fill = min(trigger * 0.995, 10.3)
        expected = fill / 11.0 - 1.0 - 0.002
        self.assertAlmostEqual(record["mother_net_return"],
                               round(expected, 6), places=6)

    def test_mother_skip_reasons(self):
        cal = calendar_days(4)
        day_map = {
            ("20250103", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250104", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        no_up = self._mother([cand("20250102", "600001.SH")], day_map, cal)
        self.assertEqual(no_up[("20250102", "600001.SH")]["no_up_limit"], True)
        no_t1 = self._mother(
            [cand("20250104", "600001.SH")], day_map, cal
        )
        self.assertEqual(
            no_t1[("20250104", "600001.SH")]["no_t1_trading_day"], True
        )
        day_map_no_t1 = {
            ("20250103", "600002.SH"): price(11.0, 10.8, 11.0),
        }
        no_price = self._mother(
            [cand("20250103", "600002.SH")], day_map_no_t1, cal
        )
        self.assertEqual(
            no_price[("20250103", "600002.SH")]["no_t1_price"], True
        )

    def test_mother_adj_symmetric_raw_flag(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0, adj=None),
            ("20250103", "600001.SH"): price(
                11.2, 10.8, 11.4, adj=5.0, pre_close=11.0
            ),
        }
        mother = self._mother(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        record = mother[("20250102", "600001.SH")]
        self.assertEqual(record["adj_symmetric_raw"], True)
        expected = 11.4 / 11.0 - 1.0 - 0.002
        self.assertAlmostEqual(record["mother_net_return"],
                               round(expected, 6), places=6)

    def _account(self, rows, day_map, cal, cum20=None, line="main"):
        cands = mark_selection(pd.DataFrame(rows))
        return simulate_s2_account(
            cands, line, day_map, cal, contract(), cum20
        )

    def test_simulate_executable_d1_close(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        trades, equity = self._account(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        self.assertEqual(len(trades), 1)
        trade = trades[0]
        self.assertEqual(trade["executable"], True)
        self.assertEqual(trade["exit_reason"], "d1_close")
        self.assertEqual(trade["entry_price"], 11.0)
        self.assertEqual(trade["exit_date"], "20250103")
        self.assertEqual(trade["entry_date"], "20250102")
        expected_net = round(11.4 / 11.0 - 1.0 - 0.002, 6)
        self.assertAlmostEqual(trade["net_return"], expected_net, places=6)
        self.assertEqual(len(equity), len(cal))
        self.assertAlmostEqual(
            equity[-1]["account_equity"], 1.0 + expected_net / 2.0, places=5
        )

    def test_simulate_stop_loss_conservative_fill(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.3, 10.6),
        }
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        trade = trades[0]
        trigger = 11.0 * 0.97
        fill = min(trigger * 0.995, 10.3)
        self.assertEqual(trade["exit_reason"], "stop_loss")
        self.assertEqual(trade["exit_price"], round(fill, 6))
        self.assertEqual(trade["stop_trigger_price"],
                         round(trigger, 6))
        self.assertAlmostEqual(
            trade["gross_return"], round(fill / 11.0 - 1.0, 6), places=6
        )

    def test_simulate_one_word_up_unbuyable(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 11.0, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        trade = trades[0]
        self.assertEqual(trade["one_word_limit_up_unbuyable"], True)
        self.assertEqual(trade["executable"], False)

    def test_simulate_no_up_limit(self):
        cal = calendar_days(4)
        day_map = {
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        self.assertEqual(trades[0]["no_up_limit"], True)

    def test_simulate_no_t1_trading_day(self):
        cal = calendar_days(3)
        day_map = {
            ("20250103", "600001.SH"): price(11.0, 10.8, 11.0),
        }
        trades, _ = self._account(
            [cand("20250103", "600001.SH")], day_map, cal
        )
        self.assertEqual(trades[0]["no_t1_trading_day"], True)

    def test_simulate_no_t1_price(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
        }
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        self.assertEqual(trades[0]["no_t1_price"], True)

    def test_simulate_corporate_action_unresolved(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(
                11.0, 10.8, 11.0, adj=None, pre_close=10.0
            ),
            ("20250103", "600001.SH"): price(
                11.2, 10.8, 11.4, adj=None, pre_close=10.0
            ),
        }
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal
        )
        self.assertEqual(trades[0]["corporate_action_unresolved"], True)
        self.assertEqual(trades[0]["executable"], False)

    def test_simulate_market_state_skip(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        cum20 = {"20250101": 0.0, "20250102": 3.0, "20250103": 0.0}
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal, cum20=cum20
        )
        self.assertEqual(trades[0]["market_state_skip"], True)
        self.assertEqual(trades[0]["skipped_reason"], "market_state_up")
        self.assertEqual(trades[0]["executable"], False)

    def test_simulate_empty_candidates_with_skip_branch(self):
        cal = calendar_days(4)
        day_map = {}
        cum20 = {"20250101": 3.0, "20250102": 0.0, "20250103": 0.0}
        rows = mark_selection(pd.DataFrame([cand("20250102", "600001.SH")]))
        empty = rows.iloc[0:0]
        trades, equity = self._account(empty, day_map, cal, cum20=cum20)
        self.assertEqual(trades, [])
        self.assertEqual(len(equity), len(cal))

    def test_simulate_circuit_breaker_lockout(self):
        cal = calendar_days(10)
        day_map = {}
        for day, code in (
            ("20250102", "600001.SH"), ("20250103", "600002.SH"),
            ("20250104", "600003.SH"), ("20250105", "600004.SH"),
            ("20250106", "600005.SH"),
        ):
            day_map[(day, code)] = price(11.0, 10.8, 11.0)
        for day in ("20250103", "20250104", "20250105", "20250106",
                    "20250107"):
            day_map[(day, "600001.SH")] = price(11.2, 10.3, 10.6)
            day_map[(day, "600002.SH")] = price(11.2, 10.3, 10.6)
            day_map[(day, "600003.SH")] = price(11.2, 10.3, 10.6)
            day_map[(day, "600004.SH")] = price(11.2, 10.8, 11.4)
            day_map[(day, "600005.SH")] = price(11.2, 10.8, 11.4)
        rows = [
            cand("20250102", "600001.SH"),
            cand("20250103", "600002.SH"),
            cand("20250104", "600003.SH"),
            cand("20250105", "600004.SH"),
            cand("20250106", "600005.SH"),
        ]
        trades, _ = self._account(rows, day_map, cal)
        stops = [t for t in trades if t["exit_reason"] == "stop_loss"]
        self.assertEqual(len(stops), 3)
        skipped = [t for t in trades if t["circuit_breaker_skip"]]
        self.assertEqual(len(skipped), 1)
        self.assertTrue(skipped[0]["skipped_reason"].startswith("lockout_"))

    def test_simulate_t1_open_exit(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.3, 10.6),
        }
        trades, _ = self._account(
            [cand("20250102", "600001.SH")], day_map, cal,
            line="t1_open_exit",
        )
        self.assertEqual(trades[0]["exit_reason"], "d1_open")
        self.assertEqual(trades[0]["exit_price"], 11.2)

    def test_simulate_no_overheat_keeps_row(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        row = cand("20250102", "600001.SH", max_board_height=8.0)
        pool, _ = apply_overheat_filter(
            mark_selection(pd.DataFrame([row])), contract()
        )
        main_cands = line_candidates(pool, "main")
        self.assertEqual(len(main_cands), 0)
        no_cands = line_candidates(pool, "no_overheat")
        trades, _ = simulate_s2_account(
            no_cands, "no_overheat", day_map, cal, contract()
        )
        self.assertEqual(trades[0]["executable"], True)

    def test_elastic_stats(self):
        stats = elastic_stats([0.05, -0.02, 0.03])
        self.assertEqual(stats["n"], 3)
        self.assertEqual(stats["mean"], round(0.06 / 3, 6))
        self.assertEqual(stats["win_rate"], round(2 / 3, 6))
        self.assertEqual(stats["profit_factor"],
                         round(0.08 / 0.02, 6))
        self.assertEqual(stats["payoff_ratio"],
                         round(0.04 / 0.02, 6))
        self.assertAlmostEqual(
            stats["geometric_growth"],
            round(1.05 * 0.98 * 1.03 - 1.0, 6), places=6
        )

    def test_compute_gates_elastic(self):
        executable = [
            {"net_return": 0.02},
            {"net_return": 0.01},
            {"net_return": -0.005},
        ]
        equity = [{"drawdown": -0.02}, {"drawdown": -0.25}]
        gates = compute_gates_elastic(
            executable, [], equity, 100, contract()
        )
        by_id = {g["gate_id"]: g for g in gates}
        self.assertEqual(len(gates), 6)
        self.assertEqual(by_id["e1_mean_positive"]["passed"], True)
        self.assertEqual(by_id["e2_profit_factor"]["passed"], True)
        self.assertEqual(by_id["e3_payoff_ratio"]["passed"], True)
        self.assertEqual(by_id["e4_max_drawdown"]["passed"], True)
        self.assertEqual(by_id["e5_min_executable_trades"]["passed"], False)
        self.assertEqual(by_id["e6_min_trading_days"]["passed"], True)

    def test_hypothesis_lines_stats_s2(self):
        cal = calendar_days(4)
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 10.8, 11.0),
            ("20250103", "600001.SH"): price(11.2, 10.8, 11.4),
        }
        cands = mark_selection(pd.DataFrame(
            [cand("20250102", "600001.SH")]
        ))
        trades_by_line = {}
        equity_by_line = {}
        for line in ALL_LINES:
            line_cands = line_candidates(cands, line)
            trades, equity = simulate_s2_account(
                line_cands, line, day_map, cal, contract()
            )
            trades_by_line[("L1", line)] = trades
            equity_by_line[("L1", line)] = equity
        rows = hypothesis_lines_stats_s2(
            trades_by_line, equity_by_line, contract()
        )
        main_row = [r for r in rows if r["line"] == "main"][0]
        self.assertEqual(main_row["n_executable"], 1)
        self.assertAlmostEqual(
            main_row["mean_net"], round(11.4 / 11.0 - 1.0 - 0.002, 6),
            places=6
        )


if __name__ == "__main__":
    unittest.main()
