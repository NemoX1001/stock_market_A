"""M6 每日信号验收器离线测试（不连库）。

覆盖：契约/哈希/业务键检查、信号语义检查、冻结候选交叉核对；数据库重算路径
由真实试点（库上跑 verify）覆盖。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from m6_daily_signal import (  # noqa: E402
    SIGNAL_COLUMNS,
    assemble_day_signal,
    hash_series,
)
from verify_m6_daily_signal import (  # noqa: E402
    check_schema,
    check_signal_semantics,
    frozen_cross_check,
)

FROZEN_CANDIDATES = PROJECT_ROOT / (
    "reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038"
    "/candidates.csv.gz"
)
DATE = "20260728"


def _event(ts_code: str, **overrides) -> dict:
    row = {
        "trade_date": DATE, "ts_code": ts_code, "event_type": "U",
        "primary_source": "limit_list_d", "primary_name": "测试股",
        "event_conflict": False, "source_gap": False,
        "research_eligible_post_close": True, "ll_zero_time_sentinel": False,
        "ll_limit_times": 1, "ll_first_time": 100000.0, "ll_open_times": 0,
        "ll_amount": 800000.0, "ll_limit_amount": 50000.0,
        "ll_float_mv": 2000000.0, "ll_total_mv": 3000000.0,
        "ll_turnover_ratio": 5.0, "ll_fd_amount": 60000.0,
        "kpl_statuses_json": '["首板"]', "ll_up_stat": "1/1",
    }
    row.update(overrides)
    return row


def _prices(ts_code: str, amount: float = 9e7, up_limit: float = 10.0,
            open_px: float = 9.5, low: float = 9.4) -> pd.DataFrame:
    return pd.DataFrame([{
        "trade_date": DATE, "ts_code": ts_code, "open": open_px, "high": 10.0,
        "low": low, "close": 10.0, "pre_close": 9.1, "pct_chg": 9.9,
        "vol": 100000, "amount": amount, "limit_times": 1, "up_limit": up_limit,
    }])


def _basic(ts_code: str) -> pd.DataFrame:
    return pd.DataFrame([{
        "ts_code": ts_code, "name": "测试股", "market": "主板",
        "list_date": "19900101",
    }]).set_index("ts_code")


def assemble(date: str = DATE, code: str = "000001.SZ",
             theme: bool = True) -> pd.DataFrame:
    events = pd.DataFrame([_event(code)])
    theme_map = {(date, code): theme}
    return assemble_day_signal(
        events, set(), 0, theme_map, pd.DataFrame(),
        _prices(code), _basic(code), 0.5, "range",
    )


class SchemaCheckTest(unittest.TestCase):
    def test_valid_frame_passes(self) -> None:
        frame = assemble()
        check_schema(frame)

    def test_wrong_columns_fail(self) -> None:
        frame = assemble()
        bad = frame.rename(columns={"ts_code": "code"})
        with self.assertRaises(RuntimeError):
            check_schema(bad)

    def test_duplicate_keys_fail(self) -> None:
        frame = assemble()
        dup = pd.concat([frame, frame], ignore_index=True)
        with self.assertRaises(RuntimeError):
            check_schema(dup)

    def test_bad_hash_fails(self) -> None:
        frame = assemble()
        bad = frame.copy()
        bad.loc[0, "row_hash"] = "x" * 64
        with self.assertRaises(RuntimeError):
            check_schema(bad)

    def test_legacy_contract_fills_position_columns(self) -> None:
        frame = assemble()
        legacy = frame.drop(
            columns=[
                "price_pct_60", "gain_5d", "low_pos_weak",
                "preview", "row_hash",
            ]
        )
        legacy["row_hash"] = hash_series(legacy, list(legacy.columns))
        contract = check_schema(legacy)
        self.assertEqual(contract, "legacy")
        for column in ("price_pct_60", "gain_5d", "low_pos_weak"):
            self.assertIn(column, legacy.columns)
            self.assertTrue(legacy[column].isna().all())
        self.assertEqual(bool(legacy["preview"].iloc[0]), False)

    def test_no_preview_contract_fills_preview_zero(self) -> None:
        frame = assemble()
        no_preview = frame.drop(columns=["preview"])
        # 无 preview 的历史产物：行哈希按其实际列（不含 preview）计算
        no_preview["row_hash"] = hash_series(
            no_preview, [c for c in no_preview.columns if c != "row_hash"]
        )
        contract = check_schema(no_preview)
        self.assertEqual(contract, "full")
        self.assertEqual(bool(no_preview["preview"].iloc[0]), False)


class SignalSemanticsTest(unittest.TestCase):
    def test_valid_passes(self) -> None:
        frame = assemble()
        check_signal_semantics(frame)

    def test_is_signal_violation_fails(self) -> None:
        frame = assemble()
        bad = frame.copy()
        bad.loc[0, "is_signal"] = not bool(bad.loc[0, "is_signal"])
        with self.assertRaises(RuntimeError):
            check_signal_semantics(bad)

    def test_overheat_height_mismatch_fails(self) -> None:
        frame = assemble()
        bad = frame.copy()
        bad.loc[0, "overheat"] = True
        bad.loc[0, "max_board_height"] = 3  # < 7，与 overheat 矛盾
        with self.assertRaises(RuntimeError):
            check_signal_semantics(bad)

    def test_low_pos_weak_violation_fails(self) -> None:
        frame = assemble()
        bad = frame.copy()
        bad.loc[0, "price_pct_60"] = 0.1  # 低位 → low_pos_weak 应为 True
        bad.loc[0, "low_pos_weak"] = False
        with self.assertRaises(RuntimeError):
            check_signal_semantics(bad)
        ok = frame.copy()
        ok.loc[0, "price_pct_60"] = 0.1
        ok.loc[0, "low_pos_weak"] = True
        check_signal_semantics(ok)


class FrozenCrossCheckTest(unittest.TestCase):
    def test_matches_frozen_candidates(self) -> None:
        frozen = pd.read_csv(
            FROZEN_CANDIDATES, dtype={"trade_date": str, "ts_code": str}
        )
        frozen = frozen[frozen["trade_date"] == DATE].copy()
        frame = frozen[[
            "trade_date", "ts_code", "board_streak", "layer", "excluded",
            "theme_leader",
        ]].copy()
        frozen_cross_check(frame, FROZEN_CANDIDATES)

    def test_mismatch_fails(self) -> None:
        frozen = pd.read_csv(
            FROZEN_CANDIDATES, dtype={"trade_date": str, "ts_code": str}
        )
        frozen = frozen[frozen["trade_date"] == DATE].copy()
        frame = frozen[[
            "trade_date", "ts_code", "board_streak", "layer", "excluded",
            "theme_leader",
        ]].copy()
        bad = frame.copy().reset_index(drop=True)
        bad.loc[0, "theme_leader"] = not bool(bad.loc[0, "theme_leader"])
        with self.assertRaises(RuntimeError):
            frozen_cross_check(bad, FROZEN_CANDIDATES)


if __name__ == "__main__":
    unittest.main()
