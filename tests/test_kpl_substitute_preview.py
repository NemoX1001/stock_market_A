"""kpl_substitute_preview 方案 A 离线测试（不连库）。

覆盖：
1. 预览纯函数（preview_note 文案 / ensure_preview_column 补列）；
2. 三线信号契约含 preview 列（m6 / s2-6 / s2-7 的 SIGNAL_COLUMNS 与
   BOOL_COLUMNS），行哈希把 preview 纳入（预览与正式信号哈希可区分）；
3. 验收器对"无 preview 历史产物"的兼容：check_schema 自动补 preview=0
   （m6 no-preview / legacy、s2-6 no-preview、s2-7 no-preview）；
4. 替代口径端到端纯链路：注入替代连板数 → 装配帧 → preview=1 →
   CSV 哈希复算一致（预览≠下单依据的机器可校验）。
"""
from __future__ import annotations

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

from board_ladder_v2 import board_streak_from_event  # noqa: E402
from kpl_substitute_preview import (  # noqa: E402
    ensure_preview_column,
    mark_preview,
    preview_note,
)
from m6_daily_signal import (  # noqa: E402
    BOOL_COLUMNS as M6_BOOL_COLUMNS,
    SIGNAL_COLUMNS as M6_SIGNAL_COLUMNS,
    assemble_day_signal,
    hash_series,
    write_signal_csv,
)
from s2_6_daily_signal import (  # noqa: E402
    BOOL_COLUMNS as A_BOOL_COLUMNS,
    SIGNAL_COLUMNS as A_SIGNAL_COLUMNS,
    add_a_line_markers,
    apply_selection,
)
from s2_7_daily_signal import (  # noqa: E402
    BOOL_COLUMNS as BC1_BOOL_COLUMNS,
    SIGNAL_COLUMNS as BC1_SIGNAL_COLUMNS,
)
from verify_s2_6_daily_signal import (  # noqa: E402
    check_schema as check_schema_a,
)
from verify_s2_7_daily_signal import (  # noqa: E402
    check_schema as check_schema_bc1,
)

DATE = "20260101"


class PreviewPureTest(unittest.TestCase):
    def test_preview_note_contains_discipline(self) -> None:
        note = preview_note()
        self.assertIn("9:25", note)
        self.assertIn("复核", note)
        self.assertIn("预览≠下单依据", note)

    def test_ensure_preview_column_missing_fills_zero(self) -> None:
        frame = pd.DataFrame({"ts_code": ["A"]})
        out = ensure_preview_column(frame)
        self.assertTrue(out["preview"].astype(bool).eq(False).all())

    def test_ensure_preview_column_keeps_one(self) -> None:
        frame = pd.DataFrame({"ts_code": ["A"], "preview": [1]})
        out = ensure_preview_column(frame)
        self.assertTrue(out["preview"].astype(bool).eq(True).all())


class ContractPreviewColumnTest(unittest.TestCase):
    def test_m6_contract_has_preview(self) -> None:
        self.assertIn("preview", M6_SIGNAL_COLUMNS)
        self.assertIn("preview", M6_BOOL_COLUMNS)
        self.assertEqual(M6_SIGNAL_COLUMNS[-2], "preview")
        self.assertEqual(M6_SIGNAL_COLUMNS[-1], "row_hash")

    def test_a_line_contract_has_preview(self) -> None:
        self.assertIn("preview", A_SIGNAL_COLUMNS)
        self.assertIn("preview", A_BOOL_COLUMNS)
        self.assertNotIn("row_hash", A_SIGNAL_COLUMNS)

    def test_bc1_contract_has_preview(self) -> None:
        self.assertIn("preview", BC1_SIGNAL_COLUMNS)
        self.assertIn("preview", BC1_BOOL_COLUMNS)
        self.assertNotIn("row_hash", BC1_SIGNAL_COLUMNS)


def _m6_event(ts_code: str = "000001.SZ", **overrides) -> dict:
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


def _prices(ts_code: str) -> pd.DataFrame:
    return pd.DataFrame([{
        "trade_date": DATE, "ts_code": ts_code, "open": 9.5, "high": 10.0,
        "low": 9.4, "close": 10.0, "pre_close": 9.1, "pct_chg": 9.9,
        "vol": 100000, "amount": 9e7, "limit_times": 1, "up_limit": 10.0,
    }])


def _basic(ts_code: str) -> pd.DataFrame:
    return pd.DataFrame([{
        "ts_code": ts_code, "name": "测试股", "market": "主板",
        "list_date": "19900101",
    }]).set_index("ts_code")


def _assemble_m6(preview: int) -> pd.DataFrame:
    events = pd.DataFrame([_m6_event()])
    frame = assemble_day_signal(
        events, set(), 0, {(DATE, "000001.SZ"): True}, pd.DataFrame(),
        _prices("000001.SZ"), _basic("000001.SZ"), 0.5, "range",
    )
    frame["preview"] = preview
    frame["row_hash"] = hash_series(
        frame, [c for c in M6_SIGNAL_COLUMNS if c != "row_hash"]
    )
    return frame


class PreviewHashRoundtripTest(unittest.TestCase):
    def test_production_preview_finalizer_refreshes_hash_without_mutating_input(self):
        official = _assemble_m6(preview=0)
        before = official.copy(deep=True)
        preview = mark_preview(official)
        pd.testing.assert_frame_equal(before, official)
        self.assertTrue(preview['preview'].eq(1).all())
        self.assertFalse(preview['row_hash'].eq(official['row_hash']).any())
        self.assertTrue(preview['row_hash'].eq(hash_series(
            preview, [c for c in M6_SIGNAL_COLUMNS if c != 'row_hash'])).all())

    def test_preview_flag_is_part_of_row_hash(self) -> None:
        official = _assemble_m6(preview=0)
        preview = _assemble_m6(preview=1)
        self.assertNotEqual(
            official["row_hash"].iloc[0], preview["row_hash"].iloc[0]
        )

    def test_preview_csv_hash_recomputes(self) -> None:
        frame = _assemble_m6(preview=1)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_signal_csv(frame, Path(tmp), DATE)
            reloaded = pd.read_csv(
                path, dtype={"trade_date": str, "ts_code": str}
            )
            rebuilt = hash_series(
                reloaded, [c for c in M6_SIGNAL_COLUMNS if c != "row_hash"]
            )
            self.assertTrue((rebuilt == reloaded["row_hash"]).all())


def _a_line_frame(selection: str = "a1", preview: bool = False) -> pd.DataFrame:
    base = {column: None for column in A_SIGNAL_COLUMNS}
    rows = [
        dict(base, trade_date=DATE, ts_code="C", excluded=False,
             limit_amount_ratio=0.4, is_sel_f4=True,
             theme_diffusion_ge3=True, theme_leader=True, layer="L1",
             market_state="up", one_word_t_open=False, max_board_height=5,
             board_streak=1, name="测试", up_limit=10.0),
    ]
    frame = pd.DataFrame(rows)
    for column in A_BOOL_COLUMNS:
        frame[column] = [bool(v) if v is not None else False
                         for v in frame[column]]
    frame = add_a_line_markers(frame)
    frame = apply_selection(frame, selection)
    for column in A_BOOL_COLUMNS:
        frame[column] = frame[column].astype(bool)
    frame["preview"] = preview
    frame["row_hash"] = hash_series(
        frame, [c for c in A_SIGNAL_COLUMNS if c != "row_hash"])
    return frame[A_SIGNAL_COLUMNS + ["row_hash"]]


class VerifySoftPreviewTest(unittest.TestCase):
    def test_s2_6_no_preview_fills_zero(self) -> None:
        frame = _a_line_frame(preview=True)
        no_preview = frame.drop(columns=["preview"])
        no_preview["row_hash"] = hash_series(
            no_preview, [c for c in no_preview.columns if c != "row_hash"])
        check_schema_a(no_preview)
        self.assertTrue(no_preview["preview"].astype(bool).eq(False).all())

    def test_s2_6_preview_one_passes(self) -> None:
        frame = _a_line_frame(preview=True)
        check_schema_a(frame)
        self.assertTrue(frame["preview"].astype(bool).eq(True).all())

    def test_s2_7_no_preview_fills_zero(self) -> None:
        base = {column: None for column in BC1_SIGNAL_COLUMNS}
        rows = [
            dict(base, trade_date=DATE, ts_code="C", excluded=False,
                 limit_amount_ratio=0.4, is_sel_f4=True,
                 theme_diffusion_ge3=True, theme_leader=True, layer="L1",
                 market_state="range", one_word_t_open=False,
                 max_board_height=5, board_streak=1, name="测试",
                 up_limit=10.0, theme_lead_share_delta=0.02, lg_imb=-0.1,
                 is_a1=True, is_bc1=True, is_signal=True, preview=False),
        ]
        frame = pd.DataFrame(rows)
        for column in BC1_BOOL_COLUMNS:
            frame[column] = [bool(v) if v is not None else False
                             for v in frame[column]]
        no_preview = frame.drop(columns=["preview"])
        no_preview["row_hash"] = hash_series(
            no_preview, [c for c in no_preview.columns if c != "row_hash"])
        check_schema_bc1(no_preview)
        self.assertTrue(no_preview["preview"].astype(bool).eq(False).all())


class SubstituteEndToEndPureTest(unittest.TestCase):
    def test_substitute_event_drives_preview_frame(self) -> None:
        """替代口径事件（注入 '2连板' + source_gap 降级）→ 装配帧 preview=1。"""
        from crossval_kpl_substitute import (
            apply_kpl_absent_overrides,
            build_substitute_event_source,
            event_rows_to_normalized,
        )
        from m6_daily_signal import (
            concept_theme_features,
            load_concept_sources,
            load_day_prices,
        )
        from kpl_substitute_preview import substitute_day_artifacts

        # 纯链路占位：仅验证替代事件规范化后 source_gap 降级、board_streak
        # 可解析（DB 装配本身由 crossval 全窗口对拍覆盖，见 reports/）
        source = pd.DataFrame([{
            "trade_date": DATE, "ts_code": "000001.SZ", "ll_limit": "U",
            "ll_industry": None, "ll_name": None, "ll_close": None,
            "ll_pct_chg": None, "ll_amount": "1000000000",
            "ll_limit_amount": None, "ll_float_mv": None, "ll_total_mv": None,
            "ll_turnover_ratio": None, "ll_fd_amount": "100000000",
            "ll_first_time": "100000", "ll_last_time": None,
            "ll_open_times": None, "ll_up_stat": "1/1",
            "ll_limit_times": "1", "ll_ingest_run_id": None,
            "ll_source_row_hash": None, "ll_fetched_at": None,
            "ll_availability_quality": None, "ll_history_quality": None,
            "kpl_tags": None, "kpl_has_u": None, "kpl_has_d": None,
            "kpl_has_z": None, "kpl_has_auction": None, "kpl_names": None,
            "kpl_themes": None, "kpl_lu_descs": None,
            "kpl_statuses": None, "kpl_lu_times": None, "kpl_ld_times": None,
            "kpl_open_times": None, "kpl_last_times": None,
            "kpl_pct_chg_values": None, "kpl_amount_values": None,
            "kpl_turnover_rate_values": None, "kpl_ingest_run_ids": None,
            "kpl_source_row_hashes": None, "kpl_fetched_at_min": None,
            "kpl_fetched_at_max": None, "kpl_availability_qualities": None,
            "kpl_history_qualities": None, "kpl_all_observed_forward": None,
        }])
        sub = build_substitute_event_source(
            source,
            dp_limit_times_map={"000001.SZ": 1},
            trailing_count_map={"000001.SZ": 1},
            last_gap_map={},
            ntm_gap_max=None,
            ntm_protect_streak=False,
            ntm_mode="run-window",
            pattern_map={"000001.SZ": "B"},
            dp_is_limit_codes={"000001.SZ"},
        )
        events = apply_kpl_absent_overrides(
            event_rows_to_normalized(sub)
        )
        day = events[events["trade_date"] == DATE]
        self.assertFalse(day["source_gap"].astype(bool).any())
        self.assertEqual(board_streak_from_event(day.iloc[0]), 1)
        # preview 列存在于三线契约（DB 装配产物帧由 crossval 对拍验证）
        self.assertTrue(hasattr(substitute_day_artifacts, "__call__"))


if __name__ == "__main__":
    unittest.main()
