import copy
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

from walk_forward import (  # noqa: E402
    market_state,
    one_word_limit_down,
    one_word_limit_up,
)
from walk_forward_v3 import (  # noqa: E402
    ALL_LINES,
    CONTRACT_PATH,
    DESCRIPTIVE_LINES,
    GATE_LINES,
    LAYERS,
    apply_v1_4_filters,
    hypothesis_lines_stats,
    line_candidates,
    load_contract,
    m5_baseline_stats,
    neutral_rank_and_cut,
    rolling_windows_v3,
    simulate_d2_open_exit_account,
    v3_mother_map,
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
          down: float = 9.0) -> dict:
    return {
        "open": open_, "high": max(open_, close), "low": low, "close": close,
        "pre_close": open_, "up_limit": up, "down_limit": down,
        "adj_factor": 1.0,
    }


def cand(layer: str, trade_date: str, ts_code: str = "600001.SH",
         amount: float = 30.0, excluded: bool = False,
         max_board_height: float = 3.0, broad: float = 2.0,
         rank: float | None = 1.0, is_top2: bool = True,
         reason: str = "", d1_gap_pct: float = 1.5,
         d1_pct_chg: float = 2.0) -> dict:
    return {
        "trade_date": trade_date, "ts_code": ts_code, "name": "测试股份",
        "layer": layer, "excluded": excluded, "is_top2": is_top2,
        "rank_in_day": rank, "amount_yi": amount,
        "circ_mv_yi": 50.0, "total_score": float("nan"),
        "d1_gap_pct": d1_gap_pct, "d1_pct_chg": d1_pct_chg,
        "primary_source": "limit_list_d", "event_conflict": False,
        "source_gap": False, "board_streak": 1.0, "ll_first_time": 95000.0,
        "ll_open_times": 1.0, "limit_amount_ratio": 0.5, "vol_ratio": 3.0,
        "turnover_rate": 10.0, "prev_first_board_count": 5.0,
        "broken_rate": 0.2, "max_board_height": max_board_height,
        "promotion_rate": 0.4, "sh_index_pct": 0.05,
        "market_amount_yi": 15000.0, "u_concept_count": 3.0,
        "broad_u_concept_count": broad, "max_u_member_count": 8.0,
        "max_u_market_share": 0.1, "max_is_top3_u_member": False,
        "theme_leader": False, "theme_diffusion_ge3": False,
        "height_gap": 5.0, "d1_auction_amount": 50000000.0,
        "missing_reason": "", "exclude_reasons": reason,
    }


def build_cands(calendar: list[str]) -> pd.DataFrame:
    """每层 4 个合格候选 + 1 个排除行；L1 首日过热（mbh>=7）、次日分散。"""
    rows: list[dict] = []
    for layer, code_prefix in (("L1", "6001"), ("L2", "6002"), ("L3", "6003")):
        for i in range(4):
            rows.append(cand(
                layer, calendar[i], f"{code_prefix}{i:02d}.SH",
                amount=30.0 + i,
                max_board_height=8.0 if i == 0 else 3.0,
                broad=4.0 if (layer == "L1" and i == 1) else 2.0,
            ))
        rows.append(cand(
            layer, calendar[5], f"{code_prefix}90.SH", excluded=True,
            rank=None, is_top2=False, reason="st_excluded",
        ))
        rows.append(cand(
            layer, calendar[6], f"{code_prefix}91.SH",
            max_board_height=float("nan"), broad=float("nan"),
            rank=1.0, is_top2=True,
        ))
    return pd.DataFrame(rows)


class ContractTests(unittest.TestCase):
    def test_contract_load(self):
        data = contract()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["execution"]["market_state_skip"], ["up"])
        self.assertEqual(data["filters"]["v1_4"]["overheat"]["threshold"], 7)
        self.assertEqual(
            data["filters"]["v1_4"]["dispersion"]["threshold"], 3
        )
        self.assertFalse(
            data["filters"]["v1_4"]["dispersion"]["missing_fill"]
        )
        self.assertFalse(data["control_lines"]["d2_open_exit"]["gate"])
        self.assertTrue(data["lines"]["main"]["gate"])
        self.assertEqual(
            data["frozen_binding"]["candidate_builder_commit"],
            "99cc8b86122609149fbb7a96feb742f1094bb160",
        )
        self.assertEqual(
            data["frozen_binding"]["candidates_manifest_sha256"],
            "430742fc5bf52d5e414af1f3a3bffef0c47a72ea4039d32c9b45c90603eb5279",
        )
        self.assertEqual(
            data["frozen_binding"]["baseline_report_manifest_sha256"],
            "7950021d69a1d9a0321d95547b7717195ef14430d2588c044975b561d71a6b6e",
        )

    def test_lines_registry(self):
        self.assertEqual(LAYERS, ("L1", "L2", "L3"))
        self.assertEqual(GATE_LINES, ("main",))
        self.assertEqual(DESCRIPTIVE_LINES, ("m5_baseline", "d2_open_exit"))
        self.assertEqual(set(ALL_LINES),
                         {"main", "m5_baseline", "d2_open_exit"})


class FilterAndCutTests(unittest.TestCase):
    def setUp(self):
        self.contract = contract()
        self.calendar = calendar_days(7)
        self.cands = build_cands(self.calendar)

    def test_overheat_day_and_dispersion_row(self):
        out, counts = apply_v1_4_filters(self.cands, self.contract)
        l1 = out[out["layer"] == "L1"]
        # L1 首日 mbh=8 → 该日全部合格行过滤（过热日空仓）
        overheat_rows = out[
            (out["layer"] == "L1")
            & (out["trade_date"] == self.calendar[0])
        ]
        self.assertTrue(overheat_rows["filter_overheat"].all())
        self.assertTrue(overheat_rows["excluded"].all())
        # L1 次日 broad=4 → 行级分散过滤
        dispersion_row = l1[l1["trade_date"] == self.calendar[1]]
        self.assertEqual(len(dispersion_row), 1)
        self.assertTrue(dispersion_row.iloc[0]["filter_dispersion"])
        self.assertTrue(dispersion_row.iloc[0]["excluded"])
        self.assertIn(
            "dispersion_broad_u_concept_count_ge3",
            dispersion_row.iloc[0]["exclude_reasons"],
        )
        # max_board_height 是市场级字段：过热日为市场最高板>=7 → 全层全天空仓
        l2 = out[out["layer"] == "L2"]
        self.assertTrue(l2[l2["trade_date"] == self.calendar[0]]
                        ["filter_overheat"].all())
        self.assertEqual(counts["overheat_days"], 1)
        self.assertEqual(counts["filter_overheat_rows"], 3)
        self.assertEqual(counts["filter_dispersion_rows"], 1)
        self.assertEqual(counts["filtered_rows"], 4)
        # 缺失 broad 不填充、不进过滤
        missing = out[out["broad_u_concept_count"].isna()]
        self.assertFalse(missing["filter_dispersion"].any())
        self.assertFalse(missing["filtered"].any())

    def test_reasons_join_existing(self):
        frame = self.cands.copy()
        frame.loc[0, "exclude_reasons"] = "existing_reason"
        out, _ = apply_v1_4_filters(frame, self.contract)
        row = out.iloc[0]
        self.assertIn("existing_reason", row["exclude_reasons"])
        self.assertIn(
            "overheat_day_max_board_height_ge7", row["exclude_reasons"]
        )

    def test_neutral_rank_and_cut(self):
        out, _ = apply_v1_4_filters(self.cands, self.contract)
        out = neutral_rank_and_cut(out, self.contract)
        eligible = out[~out["excluded"]]
        for layer in LAYERS:
            layer_eligible = eligible[eligible["layer"] == layer]
            for date, group in layer_eligible.groupby("trade_date"):
                ranks = sorted(group["rank_in_day"].tolist())
                self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
                self.assertLessEqual(int(group["is_top2"].sum()), 2)
                if len(group) >= 2:
                    top = group.sort_values(
                        "amount_yi", ascending=False
                    ).iloc[0]
                    self.assertEqual(top["rank_in_day"], 1)
                    self.assertTrue(top["is_top2"])
        # 被过滤行 rank 为空、is_top2=False
        filtered = out[out["filtered"]]
        self.assertTrue(filtered["rank_in_day"].isna().all())
        self.assertFalse(filtered["is_top2"].any())

    def test_line_candidates_top1(self):
        out, _ = apply_v1_4_filters(self.cands, self.contract)
        out = neutral_rank_and_cut(out, self.contract)
        eligible = out[~out["excluded"]]
        for layer in LAYERS:
            line = line_candidates(eligible, "main", layer)
            self.assertEqual(
                line.groupby("trade_date")["ts_code"].count().max(), 1
            )
            self.assertTrue((line["rank_in_day"] == 1).all())
            self.assertTrue(line["is_top2"].all())
            self.assertEqual(
                set(line["layer"]), {layer}
            )

    def test_mother_map(self):
        out, _ = apply_v1_4_filters(self.cands, self.contract)
        out = neutral_rank_and_cut(out, self.contract)
        eligible = out[~out["excluded"]]
        mother = v3_mother_map(eligible, self.contract)
        self.assertEqual(len(mother), len(eligible))
        row = eligible.iloc[0]
        expected = (1.02 / 1.015 - 1.0 - 0.002)
        value = mother[(row.trade_date, row.ts_code)]["mother_net_return"]
        self.assertAlmostEqual(value, round(expected, 6), places=6)


class D2OpenExitEngineTests(unittest.TestCase):
    def setUp(self):
        self.contract = contract()
        self.calendar = calendar_days(8)
        self.day_map: dict = {}

    def build_candidates(self) -> pd.DataFrame:
        return pd.DataFrame([
            cand("L1", self.calendar[0], "600001.SH", amount=30.0),
            cand("L1", self.calendar[1], "600002.SH", amount=29.0),
            cand("L1", self.calendar[2], "600003.SH", amount=28.0),
            cand("L1", self.calendar[3], "600004.SH", amount=27.0),
            cand("L1", self.calendar[4], "600005.SH", amount=26.0),
        ])

    def test_d2_open_exit_executable(self):
        c = self.calendar
        cands = self.build_candidates()
        # 600001: D+1 无止损 → D+2 开盘卖出（10.5）
        self.day_map[(c[1], "600001.SH")] = price(10.0, 9.8, 10.2)
        self.day_map[(c[2], "600001.SH")] = price(10.5, 10.3, 11.0)
        # 600002: D+1 触发止损 → stop_loss
        self.day_map[(c[2], "600002.SH")] = price(10.0, 9.5, 10.0)
        self.day_map[(c[3], "600002.SH")] = price(10.5, 10.3, 11.0)
        self.day_map[(c[1], "600002.SH")] = price(10.0, 9.8, 10.2)
        # 600003: D+2 一字跌停 → held_over
        self.day_map[(c[3], "600003.SH")] = price(10.0, 9.8, 10.2)
        self.day_map[(c[4], "600003.SH")] = price(9.0, 9.0, 9.0)
        # 600004: D+2 有 adj 通过公司行动检查但缺 OHLC → held_over_no_price
        self.day_map[(c[4], "600004.SH")] = price(10.0, 9.8, 10.2)
        self.day_map[(c[5], "600004.SH")] = {
            "open": None, "high": None, "low": None, "close": None,
            "pre_close": 10.0, "up_limit": 11.0, "down_limit": 9.0,
            "adj_factor": 1.0,
        }
        # 600005: 无 D+1 价格 → no_d1_price
        trades, equity = simulate_d2_open_exit_account(
            cands, self.day_map, self.calendar, self.contract,
        )
        by_code = {t["ts_code"]: t for t in trades}
        self.assertEqual(by_code["600001.SH"]["exit_reason"], "d2_open")
        self.assertTrue(by_code["600001.SH"]["executable"])
        self.assertEqual(by_code["600001.SH"]["exit_price"], 10.5)
        self.assertEqual(by_code["600002.SH"]["exit_reason"], "stop_loss")
        self.assertTrue(by_code["600002.SH"]["executable"])
        self.assertEqual(by_code["600003.SH"]["exit_reason"],
                         "d2_one_word_limit_down")
        self.assertTrue(by_code["600003.SH"]["held_over"])
        self.assertFalse(by_code["600003.SH"]["executable"])
        self.assertEqual(by_code["600004.SH"]["exit_reason"],
                         "held_over_no_price")
        self.assertFalse(by_code["600004.SH"]["executable"])
        self.assertTrue(by_code["600005.SH"]["no_d1_price"])
        self.assertFalse(by_code["600005.SH"]["executable"])
        # 净值序列完整（覆盖全部 8 个交易日）
        self.assertEqual(len(equity), len(self.calendar))
        self.assertEqual(equity[0]["account_equity"], 1.0)
        self.assertEqual(equity[0]["daily_return"], 0.0)

    def test_d2_open_exit_one_word_up_unbuyable(self):
        c = self.calendar
        cands = self.build_candidates().head(1)
        self.day_map[(c[1], "600001.SH")] = price(11.0, 11.0, 11.0)
        trades, _ = simulate_d2_open_exit_account(
            cands, self.day_map, self.calendar, self.contract,
        )
        self.assertTrue(trades[0]["one_word_limit_up_unbuyable"])
        self.assertFalse(trades[0]["executable"])

    def test_d2_open_exit_market_state_skip(self):
        c = self.calendar
        cands = self.build_candidates().head(1)
        self.day_map[(c[1], "600001.SH")] = price(10.0, 9.8, 10.2)
        self.day_map[(c[2], "600001.SH")] = price(10.5, 10.3, 11.0)
        # 信号日 SH 20 日累计 +2.5% → up → 跳过
        sh_cum20 = {date: 2.5 for date in self.calendar}
        trades, _ = simulate_d2_open_exit_account(
            cands, self.day_map, self.calendar, self.contract,
            sh_cum20=sh_cum20,
        )
        self.assertTrue(trades[0]["market_state_skip"])
        self.assertEqual(trades[0]["skipped_reason"], "market_state_up")
        self.assertFalse(trades[0]["executable"])

    def test_d2_open_exit_range_state_trades(self):
        c = self.calendar
        cands = self.build_candidates().head(1)
        self.day_map[(c[1], "600001.SH")] = price(10.0, 9.8, 10.2)
        self.day_map[(c[2], "600001.SH")] = price(10.5, 10.3, 11.0)
        sh_cum20 = {date: 0.5 for date in self.calendar}
        trades, _ = simulate_d2_open_exit_account(
            cands, self.day_map, self.calendar, self.contract,
            sh_cum20=sh_cum20,
        )
        self.assertEqual(market_state(0.5, self.contract), "range")
        self.assertEqual(trades[0]["exit_reason"], "d2_open")
        self.assertTrue(trades[0]["executable"])

    def test_d2_open_exit_stop_conservative_fill(self):
        c = self.calendar
        cands = self.build_candidates().head(1)
        # D+1 low=9.5 <= 触发价 9.7 → 保守成交 min(9.7*0.995, 9.5)=9.5
        self.day_map[(c[1], "600001.SH")] = price(10.0, 9.5, 9.8)
        self.day_map[(c[2], "600001.SH")] = price(10.5, 10.3, 11.0)
        trades, _ = simulate_d2_open_exit_account(
            cands, self.day_map, self.calendar, self.contract,
        )
        trade = trades[0]
        self.assertEqual(trade["exit_reason"], "stop_loss")
        self.assertEqual(trade["exit_price"], 9.5)
        expected_gross = 9.5 / 10.0 - 1.0
        self.assertAlmostEqual(trade["gross_return"],
                               round(expected_gross, 6), places=6)
        self.assertAlmostEqual(trade["net_return"],
                               round(expected_gross - 0.002, 6), places=6)


class RollingAndHypothesisTests(unittest.TestCase):
    def setUp(self):
        self.contract = contract()
        # 滚动窗口长度 60 交易日：需要 >= 61 天的日历才有窗口
        self.calendar = calendar_days(61)
        self.cands = build_cands(self.calendar)

    def test_rolling_windows_filter_surface(self):
        out, _ = apply_v1_4_filters(self.cands, self.contract)
        out = neutral_rank_and_cut(out, self.contract)
        eligible = out[~out["excluded"]]
        mother = v3_mother_map(eligible, self.contract)
        # 用无交易的空表跑窗口：过滤作用面来自候选帧
        rows = rolling_windows_v3(
            out, eligible, mother, [], self.calendar, self.contract, "L1",
        )
        self.assertTrue(rows)
        # 滚动窗口按层计：L1 层内过热 1 行 + 分散 1 行
        total_filtered = sum(row["n_filtered"] for row in rows)
        self.assertEqual(total_filtered, 2)
        total_overheat = sum(row["n_filter_overheat"] for row in rows)
        self.assertEqual(total_overheat, 1)
        total_dispersion = sum(row["n_filter_dispersion"] for row in rows)
        self.assertEqual(total_dispersion, 1)

    def test_hypothesis_lines_and_m5(self):
        trades_by_line = {}
        equity_by_line = {}
        for layer in LAYERS:
            trades_by_line[(layer, "main")] = []
            equity_by_line[(layer, "main")] = []
            trades_by_line[(layer, "d2_open_exit")] = []
            equity_by_line[(layer, "d2_open_exit")] = []
        m5 = [
            {"layer": "L1", "line": "m5_baseline", "n_candidate_days": 366,
             "n_trades": 801, "n_executable": 91, "mean_net": -0.015769,
             "median_net": -0.037354, "sum_net": -1.434990,
             "win_rate": 0.296703, "final_equity": 0.5,
             "max_drawdown": -0.560099,
             "note": "M5 基线对照（数字已验收于 walk_forward_v2，不重跑，仅对照）"},
            {"layer": "L2", "line": "m5_baseline", "n_candidate_days": 366,
             "n_trades": 801, "n_executable": 69, "mean_net": -0.008136,
             "median_net": -0.041402, "sum_net": -0.561380,
             "win_rate": 0.347826, "final_equity": 0.5,
             "max_drawdown": -0.482755,
             "note": "M5 基线对照（数字已验收于 walk_forward_v2，不重跑，仅对照）"},
            {"layer": "L3", "line": "m5_baseline", "n_candidate_days": 366,
             "n_trades": 801, "n_executable": 42, "mean_net": -0.027719,
             "median_net": -0.053802, "sum_net": -1.164182,
             "win_rate": 0.380952, "final_equity": 0.5,
             "max_drawdown": -0.600271,
             "note": "M5 基线对照（数字已验收于 walk_forward_v2，不重跑，仅对照）"},
        ]
        rows = hypothesis_lines_stats(
            trades_by_line, equity_by_line, self.contract, m5_rows=m5,
        )
        self.assertEqual(len(rows), 6 + 3)
        lines = {row["line"] for row in rows}
        self.assertEqual(lines, {"main", "d2_open_exit", "m5_baseline"})
        for row in rows:
            if row["line"] == "m5_baseline":
                self.assertIn("不重跑", row["note"])

    def test_m5_baseline_stats_from_csv(self):
        trades = pd.DataFrame([
            {"line": "baseline", "layer": "L1", "trade_date": "20250116",
             "executable": "True", "net_return": "0.01"},
            {"line": "baseline", "layer": "L1", "trade_date": "20250117",
             "executable": "True", "net_return": "-0.02"},
            {"line": "baseline", "layer": "L1", "trade_date": "20250120",
             "executable": "False", "net_return": ""},
            {"line": "h3", "layer": "L1", "trade_date": "20250116",
             "executable": "True", "net_return": "0.03"},
        ])
        equity = pd.DataFrame([
            {"line": "baseline", "layer": "L1", "trade_date": "20250116",
             "account_equity": "1.0", "drawdown": "0.0"},
            {"line": "baseline", "layer": "L1", "trade_date": "20250117",
             "account_equity": "0.99", "drawdown": "-0.01"},
            {"line": "baseline", "layer": "L1", "trade_date": "20250120",
             "account_equity": "1.0", "drawdown": "0.0"},
        ])
        rows = m5_baseline_stats(trades, equity, self.contract)
        l1 = [row for row in rows if row["layer"] == "L1"][0]
        self.assertEqual(l1["n_executable"], 2)
        self.assertAlmostEqual(l1["mean_net"], -0.005, places=6)
        self.assertAlmostEqual(l1["median_net"], -0.005, places=6)
        self.assertAlmostEqual(l1["sum_net"], -0.01, places=6)
        self.assertEqual(l1["win_rate"], 0.5)
        self.assertAlmostEqual(l1["max_drawdown"], -0.01, places=6)
        self.assertEqual(l1["final_equity"], 1.0)
        self.assertIn("M5 基线对照", l1["note"])


if __name__ == "__main__":
    unittest.main()
