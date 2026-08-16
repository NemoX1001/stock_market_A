"""M6 每日信号工具离线测试（不连库）。

冻结真值：reports/board_ladder_v2_dry_run_20250116_20260728_*（v2 候选，
构建提交 99cc8b8）+ kpl_concept_research + limit_event_normalized 冻结 CSV。
验证：theme_leader / board_streak / layer 复刻与冻结一致；单日组装、市场状态、
过热/信号语义、行哈希与业务键。
"""
from __future__ import annotations

import gzip
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from board_ladder_v2 import board_streak_from_event, layer_of  # noqa: E402
from kpl_concept_research import (  # noqa: E402
    concept_day_metrics,
    load_contract as load_concept_contract,
    stock_event_day,
)
from m6_daily_signal import (  # noqa: E402
    BOOL_COLUMNS,
    BUSINESS_KEYS,
    SIGNAL_COLUMNS,
    assemble_day_signal,
    concept_theme_features,
    daily_log_row,
    hash_series,
    sh_cum20_single,
    write_signal_csv,
)

CANDIDATES_FROZEN = PROJECT_ROOT / (
    "reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
CONCEPT_DIR = PROJECT_ROOT / (
    "reports/kpl_concept_research_dry_run_20241014_20260806_cd2c8dcfee0d_20260807_234604"
)
EVENT_FROZEN = PROJECT_ROOT / (
    "reports/limit_event_normalized_v1_20180102_20260728_1c582f6491be_20260802_212212"
    "/normalized.csv.gz"
)

FROZEN_TEST_DATE = "20260728"
CONCEPT_CONTRACT = load_concept_contract()


def read_frozen_candidates(date: str) -> pd.DataFrame:
    frame = pd.read_csv(
        CANDIDATES_FROZEN, dtype={"trade_date": str, "ts_code": str}
    )
    return frame[frame["trade_date"] == date].copy()


def reconstruct_concept_frame(date: str) -> pd.DataFrame:
    csd = pd.read_csv(
        CONCEPT_DIR / "concept_stock_day.csv.gz",
        dtype={"trade_date": str, "stock_code": str, "concept_code": str},
    )
    csd = csd[csd["trade_date"] == date].copy()
    cd = pd.read_csv(
        CONCEPT_DIR / "concept_day.csv.gz",
        dtype={"trade_date": str, "concept_code": str},
    )
    cd = cd[cd["trade_date"] == date].copy()
    concept_frame = (
        csd[["trade_date", "concept_code", "concept_name", "stock_code"]]
        .drop_duplicates()
        .merge(cd[["trade_date", "concept_code", "hot_num"]],
               on=["trade_date", "concept_code"], how="left")
        .rename(columns={
            "concept_code": "ts_code", "concept_name": "name",
            "stock_code": "con_code",
        })
    )
    return concept_frame


def _status_text(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)) or value == "":
        return ""
    streak = int(float(value))
    return "首板" if streak == 1 else f"{streak}连板"


def reconstruct_event_frame(date: str) -> pd.DataFrame:
    """从冻结概念/事件 CSV 重建 raw_kpl_list 输入（U 集合以事件层为准）。"""
    csd = pd.read_csv(
        CONCEPT_DIR / "concept_stock_day.csv.gz",
        dtype={"trade_date": str, "stock_code": str, "concept_code": str},
    )
    csd = csd[csd["trade_date"] == date].copy()
    events = pd.read_csv(
        EVENT_FROZEN, dtype={"trade_date": str, "ts_code": str}
    )
    u_events = events[
        (events["trade_date"] == date) & (events["event_type"] == "U")
    ].copy()
    u_events["board_streak"] = u_events.apply(board_streak_from_event, axis=1)

    rows = []
    for _, row in u_events.iterrows():
        rows.append({
            "trade_date": date, "ts_code": str(row["ts_code"]), "tag": "涨停",
            "lu_time": None, "bid_amount": None,
            "status": _status_text(row["board_streak"]),
            "limit_order": None, "lu_limit_order": None,
        })
    seen = {str(row["ts_code"]) for row in rows}
    for _, row in csd.drop_duplicates(["trade_date", "stock_code"]).iterrows():
        code = str(row["stock_code"])
        if code in seen:
            continue
        if str(row["has_d"]).lower() == "true":
            tag, status = "跌停", ""
        elif str(row["has_z"]).lower() == "true":
            tag, status = "炸板", ""
        else:
            continue
        rows.append({
            "trade_date": date, "ts_code": code, "tag": tag,
            "lu_time": None, "bid_amount": None, "status": status,
            "limit_order": None, "lu_limit_order": None,
        })
    return pd.DataFrame(rows)


class ThemeLeaderFrozenReplicationTest(unittest.TestCase):
    maxDiff = None

    def test_theme_leader_matches_frozen_candidates(self) -> None:
        date = FROZEN_TEST_DATE
        frozen = read_frozen_candidates(date)
        candidate_keys = set(zip(frozen["trade_date"], frozen["ts_code"]))
        concept_frame = reconstruct_concept_frame(date)
        event_frame = reconstruct_event_frame(date)

        theme_map, csd_group = concept_theme_features(
            concept_frame, event_frame, candidate_keys
        )
        frozen["recomputed"] = frozen.apply(
            lambda r: bool(theme_map.get(
                (str(r["trade_date"]), str(r["ts_code"])), False
            )), axis=1
        )
        mismatches = frozen[
            frozen["recomputed"] != frozen["theme_leader"].astype(bool)
        ]
        self.assertEqual(len(mismatches), 0)
        self.assertEqual(int(frozen["theme_leader"].astype(bool).sum()),
                         int(frozen["recomputed"].sum()))

    def test_concept_day_metrics_match_frozen(self) -> None:
        date = FROZEN_TEST_DATE
        frozen_cd = pd.read_csv(
            CONCEPT_DIR / "concept_day.csv.gz",
            dtype={"trade_date": str, "concept_code": str},
        )
        frozen_cd = frozen_cd[frozen_cd["trade_date"] == date].copy()
        concept_frame = reconstruct_concept_frame(date)
        event_frame = reconstruct_event_frame(date)
        stock_day = stock_event_day(event_frame)
        metrics = concept_day_metrics(concept_frame, stock_day)
        re = metrics[metrics["trade_date"] == date].set_index("concept_code")
        frozen_map = frozen_cd.set_index("concept_code")
        for column in ("u_member_count", "u_market_share"):
            self.assertTrue(
                (frozen_map[column].astype(float)
                 == re[column].astype(float)).all(),
                msg=f"{column} 与冻结 concept_day 不一致",
            )
        self.assertEqual(
            int(frozen_cd["market_u_count"].iloc[0]),
            int(re["market_u_count"].iloc[0]),
        )


class BoardStreakFrozenReplicationTest(unittest.TestCase):
    def test_board_streak_and_layer_match_frozen_candidates(self) -> None:
        date = FROZEN_TEST_DATE
        frozen = read_frozen_candidates(date)
        events = pd.read_csv(
            EVENT_FROZEN, dtype={"trade_date": str, "ts_code": str}
        )
        day_events = events[
            (events["trade_date"] == date) & (events["event_type"] == "U")
        ].copy()
        day_events["board_streak"] = day_events.apply(
            board_streak_from_event, axis=1
        )
        by_code = day_events.set_index("ts_code")["board_streak"]
        for _, row in frozen.iterrows():
            code = str(row["ts_code"])
            self.assertIn(code, by_code.index, msg=f"缺 {code}")
            self.assertEqual(int(by_code[code]), int(row["board_streak"]),
                             msg=f"streak {code}")
            self.assertEqual(layer_of(by_code[code], None) if False else
                             layer_of(by_code[code], _ladder_contract()),
                             str(row["layer"]), msg=f"layer {code}")


def _ladder_contract():
    from board_ladder_v2 import load_contract
    return load_contract()


class PrevFirstBoardRegressionTest(unittest.TestCase):
    def test_prev_first_board_count_matches_frozen_market_summary(self) -> None:
        run_dir = PROJECT_ROOT / (
            "reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226"
            "_20260812_122038"
        )
        market = pd.read_csv(
            run_dir / "market_summary.csv.gz", dtype={"trade_date": str}
        ).set_index("trade_date")
        events = pd.read_csv(
            EVENT_FROZEN, dtype={"trade_date": str, "ts_code": str}
        )
        dates = sorted(set(events["trade_date"]))
        date = FROZEN_TEST_DATE
        prev = dates[dates.index(date) - 1]
        prev_events = events[
            (events["trade_date"] == prev) & (events["event_type"] == "U")
        ].copy()
        # 模拟 normalize_record 输出：ll_limit_times 为字符串列
        prev_events["ll_limit_times"] = prev_events["ll_limit_times"].astype(str)
        codes = set(
            str(code) for code in prev_events.loc[
                pd.to_numeric(prev_events["ll_limit_times"], errors="coerce") == 1,
                "ts_code",
            ]
        )
        self.assertEqual(len(codes), 103)
        self.assertEqual(
            len(codes), int(market.loc[date, "prev_first_board_count"])
        )
        # 若不做数字强转，字符串比较恒为空 → 证明强转必要
        raw = set(
            str(code) for code in prev_events.loc[
                prev_events["ll_limit_times"] == 1, "ts_code"
            ]
        )
        self.assertEqual(len(raw), 0)


class AssembleDaySignalTest(unittest.TestCase):
    def _event(self, ts_code: str, **overrides) -> dict:
        row = {
            "trade_date": FROZEN_TEST_DATE, "ts_code": ts_code,
            "event_type": "U", "primary_source": "limit_list_d",
            "primary_name": "测试股", "event_conflict": False,
            "source_gap": False, "research_eligible_post_close": True,
            "ll_zero_time_sentinel": False,
            "ll_limit_times": 1, "ll_first_time": 100000.0,
            "ll_open_times": 0, "ll_amount": 800000.0, "ll_limit_amount": 50000.0,
            "ll_float_mv": 2000000.0, "ll_total_mv": 3000000.0,
            "ll_turnover_ratio": 5.0, "ll_fd_amount": 60000.0,
            "kpl_statuses_json": '["首板"]', "ll_up_stat": "1/1",
        }
        row.update(overrides)
        return row

    def _prices(self, ts_code: str, amount: float = 9e7, up_limit: float = 10.0,
                open_px: float = 9.5, low: float = 9.4,
                limit_times: int = 1) -> pd.DataFrame:
        return pd.DataFrame([{
            "trade_date": FROZEN_TEST_DATE, "ts_code": ts_code,
            "open": open_px, "high": 10.0, "low": low, "close": 10.0,
            "pre_close": 9.1, "pct_chg": 9.9, "vol": 100000,
            "amount": amount, "limit_times": limit_times, "up_limit": up_limit,
        }])

    def _basic(self, ts_code: str) -> pd.DataFrame:
        return pd.DataFrame([{
            "ts_code": ts_code, "name": "测试股", "market": "主板",
            "list_date": "19900101",
        }]).set_index("ts_code")

    def test_eligible_signal_wiring(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([self._event("000001.SZ")])
        prices = self._prices("000001.SZ")
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
        )
        self.assertEqual(len(frame), 1)
        row = frame.iloc[0]
        self.assertFalse(bool(row["excluded"]))
        self.assertTrue(bool(row["theme_leader"]))
        self.assertEqual(row["layer"], "L1")
        self.assertEqual(row["board_streak"], 1)
        self.assertEqual(float(row["up_limit"]), 10.0)
        self.assertFalse(bool(row["overheat"]))
        self.assertFalse(bool(row["market_state_up"]))
        self.assertTrue(bool(row["is_signal"]))
        self.assertEqual(row["market_state"], "range")

    def test_overheat_skips_signal(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([
            self._event("000001.SZ"),
            self._event("000002.SZ", ll_limit_times=8,
                        kpl_statuses_json='["8连板"]'),
        ])
        prices = pd.concat([
            self._prices("000001.SZ"),
            self._prices("000002.SZ"),
        ])
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
        )
        self.assertEqual(int(frame["max_board_height"].iloc[0]), 8)
        self.assertTrue(bool(frame["overheat"].iloc[0]))
        self.assertFalse(bool(frame["is_signal"].iloc[0]))

    def test_market_state_up_skips_signal(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([self._event("000001.SZ")])
        prices = self._prices("000001.SZ")
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 2.5, "up",
        )
        self.assertTrue(bool(frame["market_state_up"].iloc[0]))
        self.assertFalse(bool(frame["is_signal"].iloc[0]))

    def test_sel_f4_column_semantics(self) -> None:
        date = FROZEN_TEST_DATE
        theme_map = {(date, "000001.SZ"): True}
        early = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=100000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range",
        )
        late = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=120000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range",
        )
        self.assertTrue(bool(early["is_sel_f4"].iloc[0]))
        self.assertFalse(bool(late["is_sel_f4"].iloc[0]))

    def test_sel_f4_selection_filters_signal(self) -> None:
        date = FROZEN_TEST_DATE
        theme_map = {(date, "000001.SZ"): True}
        late = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=120000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range", selection="sel_f4",
        )
        self.assertTrue(bool(late["theme_leader"].iloc[0]))
        self.assertFalse(bool(late["is_sel_f4"].iloc[0]))
        self.assertFalse(bool(late["is_signal"].iloc[0]))
        early = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=100000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range", selection="sel_f4",
        )
        self.assertTrue(bool(early["is_signal"].iloc[0]))

    def test_main_selection_keeps_frozen_semantics(self) -> None:
        date = FROZEN_TEST_DATE
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=120000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range",
        )
        self.assertFalse(bool(frame["is_sel_f4"].iloc[0]))
        self.assertTrue(bool(frame["is_signal"].iloc[0]))

    def test_main_l1_f4_selection_semantics(self) -> None:
        date = FROZEN_TEST_DATE
        theme_map = {(date, "000001.SZ"): True}
        # L1 + 首封早（F4）→ 信号（M6 判定线 v2）
        l1_early = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=100000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range", selection="main_l1_f4",
        )
        self.assertTrue(bool(l1_early["is_signal"].iloc[0]))
        # L1 + 首封晚 → 非信号
        l1_late = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", ll_first_time=120000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range", selection="main_l1_f4",
        )
        self.assertTrue(bool(l1_late["theme_leader"].iloc[0]))
        self.assertFalse(bool(l1_late["is_signal"].iloc[0]))
        # L2 + 首封早 → 非信号（层过滤：只做首板）
        l2_early = assemble_day_signal(
            pd.DataFrame([self._event(
                "000001.SZ", kpl_statuses_json='["2连板"]',
                ll_up_stat="2/2", ll_first_time=100000.0)]),
            set(), 0, theme_map, pd.DataFrame(),
            self._prices("000001.SZ"), self._basic("000001.SZ"),
            0.5, "range", selection="main_l1_f4",
        )
        self.assertEqual(l2_early["layer"].iloc[0], "L2")
        self.assertFalse(bool(l2_early["is_signal"].iloc[0]))

    def test_one_word_t_open_flagged(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([self._event("000001.SZ")])
        prices = self._prices("000001.SZ", open_px=10.0, low=9.99)
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
        )
        self.assertTrue(bool(frame["one_word_t_open"].iloc[0]))

    def test_position_columns_wired(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([self._event("000001.SZ")])
        prices = self._prices("000001.SZ")
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
            position_map={"000001.SZ": {
                "price_pct_60": 0.9, "gain_5d": 0.05}},
        )
        row = frame.iloc[0]
        self.assertEqual(float(row["price_pct_60"]), 0.9)
        self.assertEqual(float(row["gain_5d"]), 0.05)
        self.assertFalse(bool(row["low_pos_weak"]))
        frame_low = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
            position_map={"000001.SZ": {
                "price_pct_60": 0.1, "gain_5d": -0.05}},
        )
        self.assertTrue(bool(frame_low.iloc[0]["low_pos_weak"]))
        frame_none = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
        )
        self.assertTrue(pd.isna(frame_none.iloc[0]["price_pct_60"]))
        self.assertFalse(bool(frame_none.iloc[0]["low_pos_weak"]))

    def test_row_hash_roundtrip_and_schema(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([self._event("000001.SZ")])
        prices = self._prices("000001.SZ")
        theme_map = {(date, "000001.SZ"): True}
        frame = assemble_day_signal(
            events, set(), 0, theme_map, pd.DataFrame(),
            prices, self._basic("000001.SZ"), 0.5, "range",
        )
        self.assertEqual(list(frame.columns), SIGNAL_COLUMNS)
        keys = list(zip(frame["trade_date"], frame["ts_code"]))
        self.assertEqual(len(keys), len(set(keys)))
        with tempfile.TemporaryDirectory() as tmp:
            path = write_signal_csv(frame, Path(tmp), date)
            reloaded = pd.read_csv(
                path, dtype={"trade_date": str, "ts_code": str}
            )
            rebuilt = hash_series(
                reloaded, [c for c in SIGNAL_COLUMNS if c != "row_hash"]
            )
            self.assertTrue((rebuilt == reloaded["row_hash"]).all())
            self.assertTrue(
                reloaded["row_hash"].str.fullmatch(r"[0-9a-f]{64}").all()
            )
            for column in BOOL_COLUMNS:
                self.assertTrue(
                    set(reloaded[column].dropna().unique())
                    .issubset({True, False}), msg=column
                )


class MarketStateContractTest(unittest.TestCase):
    def test_s2_contract_thresholds(self) -> None:
        from m6_daily_signal import S2_CONTRACT
        from walk_forward import market_state

        self.assertEqual(
            S2_CONTRACT["benchmarks"]["market_state_up_threshold_pct"], 2.0
        )
        self.assertEqual(
            S2_CONTRACT["benchmarks"]["market_state_down_threshold_pct"], -2.0
        )
        self.assertEqual(market_state(2.5, S2_CONTRACT), "up")
        self.assertEqual(market_state(2.0, S2_CONTRACT), "up")
        self.assertEqual(market_state(-2.5, S2_CONTRACT), "down")
        self.assertEqual(market_state(0.5, S2_CONTRACT), "range")
        self.assertEqual(market_state(None, S2_CONTRACT), "unknown")


class MiscTest(unittest.TestCase):
    def test_sh_cum20_single(self) -> None:
        days = [f"202601{i:02d}" for i in range(1, 23)]
        values = {day: 0.1 for day in days}
        self.assertAlmostEqual(sh_cum20_single(values, days), 2.0, places=6)
        self.assertIsNone(sh_cum20_single({}, days))
        values["20260103"] = None  # 20 日窗口首日
        self.assertAlmostEqual(
            sh_cum20_single(values, days), 1.9, places=6
        )

    def test_daily_log_row(self) -> None:
        date = FROZEN_TEST_DATE
        events = pd.DataFrame([AssembleDaySignalTest()._event("000001.SZ")])
        prices = AssembleDaySignalTest()._prices("000001.SZ")
        frame = assemble_day_signal(
            events, set(), 0, {(date, "000001.SZ"): True}, pd.DataFrame(),
            prices, AssembleDaySignalTest()._basic("000001.SZ"), 0.5, "range",
        )
        row = daily_log_row(date, frame, "range", 1, False)
        self.assertEqual(row["pool"], 1)
        self.assertEqual(row["eligible"], 1)
        self.assertEqual(row["signals"], 1)
        self.assertEqual(row["signals_sel_f4"], 1)
        self.assertEqual(row["market_state"], "range")
        self.assertEqual(row["overheat_skip"], 0)


if __name__ == "__main__":
    unittest.main()
