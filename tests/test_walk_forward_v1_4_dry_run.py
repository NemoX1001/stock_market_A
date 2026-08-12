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

from run_walk_forward_v1_4_dry_run import (  # noqa: E402
    build_pool_survey,
    write_csv_gz,
)
from walk_forward_v1_4 import (  # noqa: E402
    CONTRACT_PATH,
    calmar_ratio,
    compute_gates,
    group_performance,
    hash_series,
    index_benchmark,
    load_contract,
    market_state,
    mother_signal_returns,
    one_word_limit_down,
    one_word_limit_up,
    rolling_windows,
    _safe_spearman,
    simulate_main_account,
    unresolved_corporate_action,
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


def cand_frame(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame["excluded"] = frame.get("excluded", False)
    frame["is_top2"] = frame.get("is_top2", True)
    frame["rank_in_day"] = frame.get("rank_in_day", 1.0)
    return frame


def cand(trade_date: str, ts_code: str = "600001.SH", name: str = "测试股份",
         score: float = 0.6, circ: float = 50.0) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": name,
        "rank_in_day": 1.0, "total_score": score, "circ_mv_yi": circ,
    }


class HashAndPriceTests(unittest.TestCase):
    def test_contract_load(self):
        data = contract()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["execution"]["sleeves"], 2)
        self.assertEqual(data["execution"]["cost_bps"], 20.0)
        self.assertEqual(data["execution"]["stop_loss_pct"], 0.03)
        self.assertEqual(data["execution"]["market_state_skip"], ["up"])
        self.assertEqual(
            data["benchmarks"]["market_state_up_threshold_pct"], 2.0
        )

    def test_market_state_classification(self):
        data = contract()
        self.assertEqual(market_state(3.0, data), "up")
        self.assertEqual(market_state(2.0, data), "up")
        self.assertEqual(market_state(0.5, data), "range")
        self.assertEqual(market_state(-3.0, data), "down")
        self.assertEqual(market_state(None, data), "unknown")

    def test_hash_series_formatting(self):
        # 确定性
        frame = pd.DataFrame({
            "a": [0.5, 123.4567890123, math.nan, None],
            "b": [True, False, True, False],
            "c": ["x", "y", "", "z"],
        })
        values = hash_series(frame, ["a", "b", "c"]).tolist()
        self.assertEqual(len(values), 4)
        self.assertEqual(
            hash_series(frame, ["a", "b", "c"]).tolist(), values
        )
        # 数值 %.10g：1.2345678901234 与 1.23456789 哈希一致
        self.assertEqual(
            hash_series(pd.DataFrame({"a": [1.2345678901234]}),
                        ["a"]).tolist(),
            hash_series(pd.DataFrame({"a": [1.23456789]}),
                        ["a"]).tolist(),
        )
        # bool → 1/0；NaN 与 None → 空串
        self.assertEqual(
            hash_series(pd.DataFrame({"a": [True]}), ["a"]).tolist(),
            hash_series(pd.DataFrame({"a": [1]}), ["a"]).tolist(),
        )
        self.assertEqual(
            hash_series(pd.DataFrame({"a": [math.nan]}), ["a"]).tolist(),
            hash_series(pd.DataFrame({"a": [None]}), ["a"]).tolist(),
        )
        self.assertNotEqual(values[0], values[1])

    def test_one_word_limits(self):
        self.assertTrue(one_word_limit_up(
            price(11.0, 11.0, 11.0, up_limit=11.0), 0.01))
        self.assertFalse(one_word_limit_up(
            price(11.0, 10.5, 10.8, up_limit=11.0), 0.01))
        self.assertTrue(one_word_limit_down(
            price(9.0, 9.0, 9.0, down_limit=9.0), 0.01))
        self.assertFalse(one_word_limit_down(
            price(9.2, 9.1, 9.1, down_limit=9.0), 0.01))

    def test_unresolved_corporate_action(self):
        d1 = price(10.0, 9.9, 10.1, adj=None)
        d2 = price(10.2, 10.1, 10.3, adj=None)
        # 复权缺失但价格连续 → 可回退
        d2_cont = dict(d2, pre_close=10.1)
        self.assertFalse(unresolved_corporate_action(d1, d2_cont, 0.005))
        # 复权缺失且价格不连续 → 不可评估
        d2_broken = dict(d2, pre_close=9.0)
        self.assertTrue(unresolved_corporate_action(d1, d2_broken, 0.005))


class SimulateAccountTests(unittest.TestCase):
    def setUp(self):
        self.calendar = calendar_days(30)
        self.contract = contract()

    def build_day_map(self, mapping: dict[tuple[str, str], dict]) -> dict:
        return mapping

    def test_basic_profitable_trade(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, equity = simulate_main_account(
            frame, day_map, self.calendar, self.contract
        )
        self.assertEqual(len(trades), 1)
        trade = trades[0]
        self.assertTrue(trade["executable"])
        self.assertEqual(trade["exit_reason"], "d2_close")
        self.assertEqual(trade["exit_date"], "20250103")
        self.assertAlmostEqual(trade["net_return"], 0.098, places=6)
        # 双资金槽等权：一只成交占用一个槽，另一槽闲置
        self.assertAlmostEqual(equity[-1]["sleeve0_value"], 1.098, places=6)
        self.assertAlmostEqual(equity[-1]["sleeve1_value"], 1.0, places=6)
        self.assertAlmostEqual(equity[-1]["account_equity"], 1.049, places=6)
        self.assertEqual(equity[-1]["drawdown"], 0.0)

    def test_stop_loss_conservative_fill(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.5, 9.6),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, _ = simulate_main_account(
            frame, day_map, self.calendar, self.contract
        )
        trade = trades[0]
        self.assertTrue(trade["executable"])
        self.assertEqual(trade["exit_reason"], "stop_loss")
        self.assertEqual(trade["exit_date"], "20250102")
        self.assertAlmostEqual(trade["stop_trigger_price"], 9.7, places=6)
        self.assertAlmostEqual(trade["exit_price"], 9.5, places=6)
        self.assertAlmostEqual(trade["net_return"], -0.052, places=6)

    def test_one_word_limit_up_unbuyable(self):
        day_map = {
            ("20250102", "600001.SH"): price(11.0, 11.0, 11.0, up_limit=11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, _ = simulate_main_account(
            frame, day_map, self.calendar, self.contract
        )
        trade = trades[0]
        self.assertTrue(trade["one_word_limit_up_unbuyable"])
        self.assertFalse(trade["executable"])
        self.assertIsNone(trade["exit_reason"])

    def test_d2_one_word_limit_down_held_over(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(9.0, 9.0, 9.0, down_limit=9.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, _ = simulate_main_account(
            frame, day_map, self.calendar, self.contract
        )
        trade = trades[0]
        self.assertTrue(trade["held_over"])
        self.assertFalse(trade["executable"])
        self.assertEqual(trade["exit_reason"], "d2_one_word_limit_down")

    def test_no_d1_price_recorded(self):
        frame = cand_frame([cand(self.calendar[-1])])
        trades, _ = simulate_main_account(
            frame, day_map := {}, self.calendar, self.contract
        )
        self.assertEqual(len(trades), 1)
        self.assertTrue(trades[0]["no_d1_price"])
        self.assertFalse(trades[0]["executable"])

    def test_consecutive_stop_breaker(self):
        day_map = {}
        rows = []
        for index in range(0, 9):
            d1_date = self.calendar[index + 1]
            if index < 3:
                # 触发止损（low == trigger）
                day_map[(d1_date, "600001.SH")] = price(10.0, 9.7, 9.8)
            else:
                day_map[(d1_date, "600001.SH")] = price(10.0, 9.9, 10.2)
                day_map[(self.calendar[index + 2], "600001.SH")] = \
                    price(10.5, 10.3, 11.0)
            rows.append(cand(self.calendar[index]))
        trades, _ = simulate_main_account(
            cand_frame(rows), day_map, self.calendar, self.contract
        )
        self.assertEqual(len(trades), 9)
        skipped = [t for t in trades if t["circuit_breaker_skip"]]
        self.assertEqual(len(skipped), 5)
        self.assertTrue(all(
            t["skipped_reason"] == "lockout_consecutive_stop_loss_3"
            for t in skipped
        ))
        self.assertEqual(
            {t["d1_trade_date"] for t in skipped},
            {self.calendar[i] for i in range(4, 9)},
        )
        executable = [t for t in trades if t["executable"]]
        self.assertEqual(len(executable), 4)  # 3 stops + 1 after lockout

    def test_drawdown_breaker_to_month_end(self):
        day_map = {}
        rows = []
        # A：大幅低开止损 → 账户回撤 -30%
        day_map[("20250102", "600001.SH")] = price(10.0, 4.0, 4.5)
        rows.append(cand("20250101"))
        # B..S：平价小幅亏损，保持回撤在 -12% 以下 20 个交易日
        for index in range(1, 19):
            d1_date = self.calendar[index + 1]
            day_map[(d1_date, "600001.SH")] = price(10.0, 9.9, 10.0)
            day_map[(self.calendar[index + 2], "600001.SH")] = \
                price(10.0, 9.9, 10.0)
            rows.append(cand(self.calendar[index]))
        # 之后的候选全部应在熔断空仓期内被跳过
        for index in range(19, 26):
            d1_date = self.calendar[index + 1]
            day_map[(d1_date, "600001.SH")] = price(10.0, 9.9, 10.0)
            day_map[(self.calendar[index + 2], "600001.SH")] = \
                price(10.0, 9.9, 10.0)
            rows.append(cand(self.calendar[index]))
        trades, _ = simulate_main_account(
            cand_frame(rows), day_map, self.calendar, self.contract
        )
        executable = [t for t in trades if t["executable"]]
        self.assertEqual(len(executable), 19)
        skipped = [t for t in trades if t["circuit_breaker_skip"]]
        self.assertEqual(len(skipped), 7)
        self.assertTrue(all(
            t["skipped_reason"] == "lockout_monthly_drawdown_12pct"
            for t in skipped
        ))
        self.assertEqual(
            min(t["d1_trade_date"] for t in skipped), self.calendar[20]
        )

    def test_sleeve_alternation(self):
        day_map = {}
        rows = []
        for index in range(2):
            code = f"60000{index + 1}.SH"
            d1_date = self.calendar[index + 1]
            day_map[(d1_date, code)] = price(10.0, 9.9, 10.2)
            day_map[(self.calendar[index + 2], code)] = \
                price(10.5, 10.3, 11.0)
            rows.append(cand(self.calendar[index], ts_code=code))
        trades, _ = simulate_main_account(
            cand_frame(rows), day_map, self.calendar, self.contract
        )
        self.assertEqual([t["sleeve"] for t in trades], [0, 1])

    def test_market_state_up_skip(self):
        # 信号日 D 的 SH 20 日累计 ≥ 2.0（up）→ D+1 空仓不买
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, equity = simulate_main_account(
            frame, day_map, self.calendar, self.contract,
            sh_cum20={"20250101": 3.0},
        )
        self.assertEqual(len(trades), 1)
        trade = trades[0]
        self.assertTrue(trade["market_state_skip"])
        self.assertEqual(trade["skipped_reason"], "market_state_up")
        self.assertFalse(trade["executable"])
        self.assertIsNone(trade["sleeve"])
        self.assertIsNone(trade["entry_price"])
        self.assertIsNone(trade["exit_reason"])
        self.assertEqual(trade["d1_trade_date"], "20250102")
        # 空仓期间权益保持 1.0
        self.assertAlmostEqual(equity[-1]["account_equity"], 1.0, places=6)
        self.assertEqual(equity[-1]["n_open_positions"], 0)

    def test_market_state_range_fills_normally(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, _ = simulate_main_account(
            frame, day_map, self.calendar, self.contract,
            sh_cum20={"20250101": 0.5},
        )
        self.assertEqual(len(trades), 1)
        trade = trades[0]
        self.assertFalse(trade["market_state_skip"])
        self.assertEqual(trade["skipped_reason"], "")
        self.assertTrue(trade["executable"])
        self.assertEqual(trade["sleeve"], 0)
        self.assertEqual(trade["exit_reason"], "d2_close")
        self.assertAlmostEqual(trade["net_return"], 0.098, places=6)

    def test_market_state_down_fills_normally(self):
        # down 不在 v1.2 空仓集合（market_state_skip=["up"]）
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, _ = simulate_main_account(
            frame, day_map, self.calendar, self.contract,
            sh_cum20={"20250101": -3.0},
        )
        self.assertEqual(len(trades), 1)
        self.assertFalse(trades[0]["market_state_skip"])
        self.assertTrue(trades[0]["executable"])

    def test_market_state_mixed_days(self):
        # up 日跳过、range 日正常撮合，sleeve 只对可成交行轮换
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
            ("20250103", "600002.SH"): price(10.0, 9.9, 10.2),
            ("20250104", "600002.SH"): price(10.5, 10.3, 11.0),
        }
        rows = [
            cand("20250101", ts_code="600001.SH"),
            cand("20250102", ts_code="600002.SH"),
        ]
        trades, _ = simulate_main_account(
            cand_frame(rows), day_map, self.calendar, self.contract,
            sh_cum20={"20250101": 3.0, "20250102": 0.5},
        )
        self.assertEqual(len(trades), 2)
        by_code = {t["ts_code"]: t for t in trades}
        self.assertTrue(by_code["600001.SH"]["market_state_skip"])
        self.assertFalse(by_code["600001.SH"]["executable"])
        self.assertFalse(by_code["600002.SH"]["market_state_skip"])
        self.assertTrue(by_code["600002.SH"]["executable"])
        self.assertEqual(by_code["600002.SH"]["sleeve"], 0)

    def test_market_state_skip_independent_of_circuit_breaker(self):
        # 熔断跳过记录不带 market_state_skip 标记，二者互斥
        day_map = {}
        rows = []
        for index in range(0, 9):
            d1_date = self.calendar[index + 1]
            if index < 3:
                day_map[(d1_date, "600001.SH")] = price(10.0, 9.7, 9.8)
            else:
                day_map[(d1_date, "600001.SH")] = price(10.0, 9.9, 10.2)
                day_map[(self.calendar[index + 2], "600001.SH")] = \
                    price(10.5, 10.3, 11.0)
            rows.append(cand(self.calendar[index]))
        cum20 = {date: 0.5 for date in self.calendar}  # 全部 range
        trades, _ = simulate_main_account(
            cand_frame(rows), day_map, self.calendar, self.contract,
            sh_cum20=cum20,
        )
        skipped = [t for t in trades if t["circuit_breaker_skip"]]
        self.assertEqual(len(skipped), 5)
        self.assertTrue(all(not t["market_state_skip"] for t in skipped))
        self.assertTrue(all(
            t["skipped_reason"].startswith("lockout_") for t in skipped
        ))

    def test_market_state_no_cum20_falls_back_to_v1(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
        }
        frame = cand_frame([cand("20250101")])
        trades, _ = simulate_main_account(
            frame, day_map, self.calendar, self.contract
        )
        self.assertEqual(len(trades), 1)
        self.assertFalse(trades[0]["market_state_skip"])
        self.assertTrue(trades[0]["executable"])
        self.assertAlmostEqual(trades[0]["net_return"], 0.098, places=6)


class MotherAndWindowTests(unittest.TestCase):
    def setUp(self):
        self.calendar = calendar_days(100)
        self.contract = contract()

    def test_mother_signal_returns(self):
        day_map = {
            ("20250102", "600001.SH"): price(10.0, 9.9, 10.2),
            ("20250103", "600001.SH"): price(10.5, 10.3, 11.0),
            ("20250103", "600002.SH"): price(11.0, 11.0, 11.0,
                                              up_limit=11.0),
        }
        eligible = pd.DataFrame([
            {"trade_date": "20250101", "ts_code": "600001.SH",
             "is_top2": True, "score_event": 0.8, "score_theme": 0.5,
             "score_fund": 0.6, "score_market": 0.4, "total_score": 0.58,
             "circ_mv_yi": 50.0},
            {"trade_date": "20250102", "ts_code": "600002.SH",
             "is_top2": False, "score_event": 0.2, "score_theme": 0.3,
             "score_fund": 0.3, "score_market": 0.4, "total_score": 0.3,
             "circ_mv_yi": 20.0},
        ])
        mother = mother_signal_returns(
            eligible, day_map, self.calendar, self.contract
        )
        self.assertAlmostEqual(
            mother[("20250101", "600001.SH")]["mother_net_return"],
            0.098, places=6,
        )
        self.assertTrue(mother[("20250102", "600002.SH")]["mother_unbuyable"])
        self.assertIsNone(mother[("20250102", "600002.SH")]["mother_net_return"])

    def test_rolling_windows(self):
        day_map = {}
        rows = []
        mother = {}
        for index in range(0, 100, 4):
            trade_date = self.calendar[index]
            d1_date = self.calendar[index + 1]
            d2_date = self.calendar[index + 2]
            day_map[(d1_date, "600001.SH")] = price(10.0, 9.9, 10.2)
            day_map[(d2_date, "600001.SH")] = price(10.5, 10.3, 11.0)
            rows.append({
                "trade_date": trade_date, "ts_code": "600001.SH",
                "is_top2": True, "score_event": 0.8, "score_theme": 0.5,
                "score_fund": 0.6, "score_market": 0.4, "total_score": 0.6,
                "circ_mv_yi": 50.0, "amount_yi": 8.0,
                "filter_overheat": False, "filter_dispersion": False,
            })
            mother[(trade_date, "600001.SH")] = {
                "mother_net_return": 0.098,
            }
        eligible = pd.DataFrame(rows)
        windows = rolling_windows(
            eligible, eligible, mother, [], self.calendar, self.contract
        )
        # (100 - 60) / 20 + 1 = 3 个完整窗口
        self.assertEqual(len(windows), 3)
        self.assertEqual(windows[0]["n_trading_days"], 60)
        self.assertGreaterEqual(windows[0]["n_eligible"], 1)
        self.assertAlmostEqual(windows[0]["mother_mean_net"], 0.098, places=6)
        self.assertIsNotNone(windows[0]["discrimination_gap"])
        self.assertEqual(windows[0]["n_filter_overheat"], 0)
        self.assertEqual(windows[0]["n_filtered"], 0)

    def test_safe_spearman_rank_based(self):
        # 秩相关：完全单调 => 1.0；含并列/NaN 的输入按平均值排名
        x = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
        y = pd.Series([0.1, 0.2, 0.3, 0.4, 0.5])
        self.assertAlmostEqual(_safe_spearman(x, y), 1.0, places=6)
        self.assertAlmostEqual(_safe_spearman(x, -y), -1.0, places=6)
        tied = pd.Series([1.0, 1.0, 2.0, 3.0, 4.0])
        tied_y = pd.Series([0.1, 0.1, 0.3, 0.4, 0.5])
        self.assertAlmostEqual(_safe_spearman(tied, tied_y), 1.0, places=6)
        self.assertIsNone(_safe_spearman(
            pd.Series([1.0, 2.0]), pd.Series([1.0, 2.0])
        ))
        self.assertIsNone(_safe_spearman(
            pd.Series([1.0, 1.0, 1.0]), pd.Series([1.0, 2.0, 3.0])
        ))


class OutputWriteTests(unittest.TestCase):
    def test_write_csv_gz_empty_frame_uses_contract_columns(self):
        import gzip
        import tempfile
        data = contract()
        spec = data["outputs"]["rolling_windows"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rolling_windows.csv.gz"
            rows, unique = write_csv_gz(path, pd.DataFrame(), spec)
            self.assertEqual(rows, 0)
            self.assertEqual(unique, 0)
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                header = stream.readline().strip()
            expected = [c for c in spec["output_columns"]]
            self.assertEqual(header.split(","), expected)

    def test_write_csv_gz_missing_contract_column_rejected(self):
        import tempfile
        data = contract()
        spec = data["outputs"]["pool_survey"]
        frame = pd.DataFrame({"trade_date": ["20250101"]})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pool_survey.csv.gz"
            with self.assertRaises(RuntimeError):
                write_csv_gz(path, frame, spec)


class PoolSurveyTests(unittest.TestCase):
    def test_pool_survey_columns_match_contract(self):
        data = contract()
        columns = data["outputs"]["pool_survey"]["output_columns"]
        cands = pd.DataFrame([{
            "trade_date": "20250101", "ts_code": "600001.SH",
            "name": "测试股份", "primary_source": "limit_list_d",
            "event_conflict": False, "source_gap": False,
            "ll_first_time": 100000.0, "ll_open_times": 1.0,
            "limit_amount_ratio": 0.5, "amount_yi": 8.0,
            "vol_ratio": 1.5, "circ_mv_yi": 50.0, "turnover_rate": 10.0,
            "prev_first_board_count": 5.0, "broken_rate": 0.2,
            "max_board_height": 3.0, "promotion_rate": 0.3,
            "sh_index_pct": 0.5, "market_amount_yi": 8000.0,
            "concept_count": 3.0, "broad_u_concept_count": 2.0,
            "max_u_market_share": 0.1, "max_is_top3_u_member": True,
            "d1_gap_pct": 2.0, "d1_auction_amount": 50000000.0,
            "score_event": 0.5, "score_theme": 0.5, "score_fund": 0.5,
            "score_market": 0.5, "total_score": 0.5,
            "missing_reason": "", "excluded": False, "exclude_reasons": "",
            "rank_in_day": 1.0, "is_top2": True,
            "filter_overheat": False, "filter_dispersion": False,
        }])
        day_map = {
            ("20250102", "600001.SH"): {
                "open": 10.0, "high": 10.3, "low": 9.9, "close": 10.2,
                "pre_close": 9.8, "up_limit": 11.0, "down_limit": 9.0,
                "adj_factor": 1.0,
            },
        }
        survey = build_pool_survey(
            cands, day_map, ["20250101", "20250102", "20250103"],
            {}, contract(),
        )
        missing = set(columns) - {"row_hash"} - set(survey.columns)
        self.assertEqual(missing, set())
        self.assertEqual(len(survey), 1)
        self.assertTrue(survey.loc[0, "has_d1_price"])
        self.assertFalse(survey.loc[0, "d1_one_word_up"])
        self.assertIsNone(survey.loc[0, "mother_net_return"])


class GroupAndGateTests(unittest.TestCase):
    def setUp(self):
        self.contract = contract()

    def test_group_performance(self):
        trades = [
            {"trade_date": "20250110", "net_return": 0.05,
             "circ_mv_yi": 30.0},
            {"trade_date": "20250210", "net_return": -0.02,
             "circ_mv_yi": 120.0},
            {"trade_date": "20250310", "net_return": 0.03,
             "circ_mv_yi": 80.0},
        ]
        eligible = pd.DataFrame({
            "circ_mv_yi": [30.0, 120.0, 80.0],
        })
        cum20 = {
            "20250110": 3.0, "20250210": -3.0, "20250310": 0.5,
        }
        rows = group_performance(trades, eligible, cum20, self.contract)
        dims = {row["dim"] for row in rows}
        self.assertEqual(dims, {"month", "market_state", "circ_tercile"})
        month = [r for r in rows if r["dim"] == "month"]
        self.assertEqual(len(month), 3)
        self.assertAlmostEqual(
            sum(r["share_of_total"] for r in month), 1.0, places=6
        )

    def test_gates_pass_and_fail(self):
        positive = [
            {"net_return": 0.03}, {"net_return": 0.02}, {"net_return": 0.01},
        ]
        negative = [
            {"net_return": -0.03}, {"net_return": -0.02},
        ]
        equity = [
            {"drawdown": 0.0, "account_equity": 1.0},
            {"drawdown": -0.05, "account_equity": 0.95},
        ]
        mother = {"p10": -0.03, "n": 100}
        group_rows = [
            {"dim": "month", "group": "202501", "sum_net": 0.05,
             "share_of_total": 0.5},
            {"dim": "month", "group": "202502", "sum_net": 0.05,
             "share_of_total": 0.5},
        ]
        gates_pass = compute_gates(
            positive, positive, equity, mother, group_rows, self.contract
        )
        self.assertTrue(gates_pass[0]["passed"])  # g1
        self.assertTrue(gates_pass[1]["passed"])  # g2
        gates_fail = compute_gates(
            negative, negative, equity, mother, group_rows, self.contract
        )
        self.assertFalse(gates_fail[0]["passed"])
        self.assertEqual(len(gates_pass), 6)

    def test_index_benchmark(self):
        frame = pd.DataFrame({
            "ts_code": ["000001.SH", "000001.SH"],
            "trade_date": ["20250101", "20250102"],
            "pct_chg": [1.0, -1.0],
        })
        result = index_benchmark(frame, "000001.SH", self.contract)
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["total_return"], -0.0001, places=6)
        self.assertAlmostEqual(result["max_drawdown"], -0.01, places=6)

    def test_calmar(self):
        equity = [
            {"account_equity": 1.0, "drawdown": 0.0},
            {"account_equity": 1.2, "drawdown": 0.0},
            {"account_equity": 0.9, "drawdown": -0.25},
        ]
        result = calmar_ratio(equity)
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["total_return"], -0.1, places=6)
        self.assertAlmostEqual(result["calmar"], -0.4, places=6)


if __name__ == "__main__":
    unittest.main()
