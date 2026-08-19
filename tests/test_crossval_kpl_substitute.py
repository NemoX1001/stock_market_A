"""crossval_kpl_substitute 对拍脚本离线测试（不连库）。

覆盖：替代连板数（ll_limit_times 优先 / ll_up_stat 回退）、kpl 列剥离、
替代口径事件源构建（丢弃 kpl-only 行、注入连板数）、kpl 缺席语义覆盖
（source_gap 降级）、概念层替代事件事实、行差异分类，以及端到端
"3天2板 边缘 → 替代口径入池 → 信号级差异" 全链路。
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

from crossval_kpl_substitute import (  # noqa: E402
    apply_kpl_absent_overrides,
    build_substitute_event_source,
    classify_row_diff,
    inject_substitute_streaks,
    ntm_run_window_exclude,
    strip_kpl_columns,
    substitute_board_streak,
    substitute_event_frame,
)
from m6_daily_signal import (  # noqa: E402
    assemble_day_signal,
    event_rows_to_normalized,
)


def source_row(
    ts_code: str,
    ll_limit_times: str | None = "1",
    ll_up_stat: str | None = None,
    kpl_statuses: list[str] | None = None,
    kpl_tags: list[str] | None = None,
    ll_first_time: str = "100000",
    ll_fd_amount: str = "100000000",
    ll_amount: str = "1000000000",
) -> dict:
    return {
        "trade_date": "20260101", "ts_code": ts_code,
        "ll_limit": "U", "ll_industry": None, "ll_name": None,
        "ll_close": None, "ll_pct_chg": None, "ll_amount": ll_amount,
        "ll_limit_amount": None, "ll_float_mv": None, "ll_total_mv": None,
        "ll_turnover_ratio": None, "ll_fd_amount": ll_fd_amount,
        "ll_first_time": ll_first_time, "ll_last_time": None,
        "ll_open_times": None, "ll_up_stat": ll_up_stat,
        "ll_limit_times": ll_limit_times, "ll_ingest_run_id": None,
        "ll_source_row_hash": None, "ll_fetched_at": None,
        "ll_availability_quality": None, "ll_history_quality": None,
        "kpl_tags": kpl_tags, "kpl_has_u": None, "kpl_has_d": None,
        "kpl_has_z": None, "kpl_has_auction": None, "kpl_names": None,
        "kpl_themes": None, "kpl_lu_descs": None, "kpl_statuses": kpl_statuses,
        "kpl_lu_times": None, "kpl_ld_times": None, "kpl_open_times": None,
        "kpl_last_times": None, "kpl_pct_chg_values": None,
        "kpl_amount_values": None, "kpl_turnover_rate_values": None,
        "kpl_ingest_run_ids": None, "kpl_source_row_hashes": None,
        "kpl_fetched_at_min": None, "kpl_fetched_at_max": None,
        "kpl_availability_qualities": None, "kpl_history_qualities": None,
        "kpl_all_observed_forward": None,
    }


class NtmRunWindowExcludeTest(unittest.TestCase):
    """run-window 规则 v3（形态串实证 + 13 日 trail 保护）。

    s==1：gap==2 → 无条件排除（Aug6w 78 NTM vs 3 首板）；gap==3 →
    trail<4 排除、trail>=4 保留；gap>=4 保留。
    s>=2：仅当 近 s+3 日板数 > s 且 trail<5 时排除（002900 trail=5 保护、
    601858/002552 trail=3 排除）；recent_boards 缺失视为不排除。
    """

    def test_fresh_board_kept_when_gap_ge_4(self) -> None:
        self.assertFalse(ntm_run_window_exclude(1, last_gap=4, recent_boards=2))
        self.assertFalse(ntm_run_window_exclude(1, last_gap=None, recent_boards=None))

    def test_fresh_board_gap2_always_excluded(self) -> None:
        # B.B 形态（3天2板）：无条件 NTM 排除（trail 不再保护；
        # 002122 型 trail=6 首板属个案，按误排接受）
        self.assertTrue(ntm_run_window_exclude(1, last_gap=2, recent_boards=2))
        self.assertTrue(ntm_run_window_exclude(
            1, last_gap=2, trailing_limit_count=6))
        self.assertTrue(ntm_run_window_exclude(
            1, last_gap=2, trailing_limit_count=10))

    def test_fresh_board_gap3_needs_trail_ge_4(self) -> None:
        # 稀疏 NTM（4天2板/5天3板，trail<=3）排除
        self.assertTrue(ntm_run_window_exclude(1, last_gap=3, trailing_limit_count=3))
        # 603106/603228 型：13 日多板（trail>=4）kpl 首板，保护
        self.assertFalse(ntm_run_window_exclude(
            1, last_gap=3, recent_boards=5, trailing_limit_count=5))
        self.assertFalse(ntm_run_window_exclude(
            1, last_gap=3, recent_boards=5, trailing_limit_count=4))

    def test_streak_kept_when_previous_board_far(self) -> None:
        # 000533 型真 2连板：连板段前 3 个非板日才有上一板 → 近5日板数==s
        self.assertFalse(ntm_run_window_exclude(2, last_gap=1, recent_boards=2))
        # 000595 型真 3连板
        self.assertFalse(ntm_run_window_exclude(3, last_gap=1, recent_boards=3))

    def test_streak_excluded_when_board_close_before_run(self) -> None:
        # 601858 型 B..BB / 002552 型 B.BB：近5日板数=3 > s=2，trail<5
        self.assertTrue(ntm_run_window_exclude(
            2, last_gap=1, recent_boards=3, trailing_limit_count=3))
        self.assertTrue(ntm_run_window_exclude(
            2, last_gap=1, recent_boards=3, trailing_limit_count=4))

    def test_streak_protected_when_trail_ge_5(self) -> None:
        # 002900 型：2连板 trail=5 → kpl 判 2连板，保护
        self.assertFalse(ntm_run_window_exclude(
            2, last_gap=1, recent_boards=3, trailing_limit_count=5))
        # 002122 型：2连板 trail=7 → 保护
        self.assertFalse(ntm_run_window_exclude(
            2, last_gap=1, recent_boards=3, trailing_limit_count=7))
        # 002827 型（9天6板 trail=8）：trail>=5 保留（orig 他因排除，无害）
        self.assertFalse(ntm_run_window_exclude(
            3, last_gap=1, recent_boards=4, trailing_limit_count=8))

    def test_streak_missing_recent_boards_protects(self) -> None:
        self.assertFalse(ntm_run_window_exclude(2, last_gap=1, recent_boards=None))


class SubstituteBoardStreakRunWindowTest(unittest.TestCase):
    def test_run_window_mode_fresh_board(self) -> None:
        # gap==2：无条件排除（含 trail>=3 的 002122 型个案）
        self.assertIsNone(substitute_board_streak(
            1, None, ntm_mode="run-window", last_gap=2))
        self.assertIsNone(substitute_board_streak(
            1, None, ntm_mode="run-window", last_gap=2,
            trailing_limit_count=6))
        # gap==3：trail<4 排除 / trail>=4 保留
        self.assertIsNone(substitute_board_streak(
            1, None, ntm_mode="run-window", last_gap=3))
        self.assertEqual(substitute_board_streak(
            1, None, ntm_mode="run-window", last_gap=3,
            trailing_limit_count=5), 1)
        # gap>=4 保留
        self.assertEqual(substitute_board_streak(
            1, None, ntm_mode="run-window", last_gap=4), 1)

    def test_run_window_mode_streak(self) -> None:
        # 近 s+3 日板数 == s → 真连板，保留
        self.assertEqual(substitute_board_streak(
            2, None, ntm_mode="run-window", last_gap=1, recent_boards=2), 2)
        # 近 s+3 日板数 > s 且 trail<5 → NTM 排除
        self.assertIsNone(substitute_board_streak(
            2, None, ntm_mode="run-window", last_gap=1, recent_boards=3,
            trailing_limit_count=3))
        # 002900 型：trail>=5 → 保护
        self.assertEqual(substitute_board_streak(
            2, None, ntm_mode="run-window", last_gap=1, recent_boards=3,
            trailing_limit_count=5), 2)
        # recent_boards 缺失 → 保护真连板
        self.assertEqual(substitute_board_streak(
            2, None, ntm_mode="run-window", last_gap=1, recent_boards=None), 2)

    def test_comb_mode_unchanged(self) -> None:
        self.assertEqual(substitute_board_streak(2, None, ntm_gap_max=3), 2)
        self.assertIsNone(substitute_board_streak(2, None, ntm_gap_max=3,
                                                  last_gap=1, trailing_limit_count=4))


class SubstituteBoardStreakTest(unittest.TestCase):
    def test_limit_times_priority(self) -> None:
        self.assertEqual(substitute_board_streak(2, None), 2)
        self.assertEqual(substitute_board_streak("1", None), 1)
        self.assertEqual(substitute_board_streak(2.0, "3/3"), 2)

    def test_up_stat_fallback(self) -> None:
        self.assertEqual(substitute_board_streak(None, "2/2"), 2)
        self.assertEqual(substitute_board_streak(None, "2/3"), None)
        self.assertEqual(substitute_board_streak(None, "首板"), None)

    def test_invalid_inputs(self) -> None:
        self.assertIsNone(substitute_board_streak(None, None))
        self.assertIsNone(substitute_board_streak(0, None))
        self.assertIsNone(substitute_board_streak(2.5, None))
        self.assertIsNone(substitute_board_streak("abc", None))

    def test_dp_limit_times_primary(self) -> None:
        # dp（日更重算，含今日）优先于 ll_limit_times
        self.assertEqual(
            substitute_board_streak(2, None, dp_limit_times=1), 1)

    def test_broken_pattern_exclusion(self) -> None:
        # N天M板：近窗口涨停次数 > 连续连板数 → None（冻结口径不入池）
        self.assertIsNone(
            substitute_board_streak(1, None, dp_limit_times=1,
                                    trailing_limit_count=2))
        self.assertIsNone(
            substitute_board_streak(2, None, dp_limit_times=2,
                                    trailing_limit_count=3))
        # 真首板 / 真连板：次数 == 连板数 → 保留
        self.assertEqual(
            substitute_board_streak(1, None, dp_limit_times=1,
                                    trailing_limit_count=1), 1)
        self.assertEqual(
            substitute_board_streak(2, None, dp_limit_times=2,
                                    trailing_limit_count=2), 2)
        # up_stat 回退同样受排除约束
        self.assertIsNone(
            substitute_board_streak(None, "2/2", dp_limit_times=None,
                                    trailing_limit_count=3))
        self.assertEqual(
            substitute_board_streak(None, "2/2", dp_limit_times=None,
                                    trailing_limit_count=2), 2)

    def test_gap_rule_exclusion(self) -> None:
        # ntm_gap_max 组合规则：排除 ⇔ trailing>S 且 last_gap<=N
        self.assertIsNone(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=2,
            last_gap=2, ntm_gap_max=3))
        # 真首板（次数==连板）即使 gap 近也不排除
        self.assertEqual(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=1,
            last_gap=2, ntm_gap_max=3), 1)
        # 真连板（dp=2 且 次数==2）永不误排（last_gap=1）
        self.assertEqual(substitute_board_streak(
            2, None, dp_limit_times=2, trailing_limit_count=2,
            last_gap=1, ntm_gap_max=3), 2)
        # N天M板 且 dp=2（003001.SZ 型）：次数>连板 且 gap 近 → 排除
        self.assertIsNone(substitute_board_streak(
            2, None, dp_limit_times=2, trailing_limit_count=3,
            last_gap=1, ntm_gap_max=3))
        # 间隔较久再涨停（last_gap>N）→ 救回
        self.assertEqual(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=3,
            last_gap=5, ntm_gap_max=3), 1)
        # last_gap 缺失（窗口内无前置涨停）→ 不排除
        self.assertEqual(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=2,
            last_gap=None, ntm_gap_max=3), 1)
        # trailing 缺失 → 不排除
        self.assertEqual(substitute_board_streak(
            1, None, dp_limit_times=1, last_gap=2, ntm_gap_max=3), 1)
        # ntm_gap_max=None → 现规则：次数>连板即排除，与 gap 无关
        self.assertIsNone(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=2,
            last_gap=5, ntm_gap_max=None))
        self.assertEqual(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=1,
            last_gap=5, ntm_gap_max=None), 1)

    def test_gap_rule_protect_streak(self) -> None:
        # 保护真连板：streak>=2 时跳过 N天M板 排除（000533/605179 型误排）
        self.assertEqual(substitute_board_streak(
            2, None, dp_limit_times=2, trailing_limit_count=6,
            last_gap=1, ntm_gap_max=3, ntm_protect_streak=True), 2)
        self.assertEqual(substitute_board_streak(
            3, None, dp_limit_times=3, trailing_limit_count=8,
            last_gap=1, ntm_gap_max=3, ntm_protect_streak=True), 3)
        # 首板（streak=1）仍受组合规则约束
        self.assertIsNone(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=3,
            last_gap=2, ntm_gap_max=3, ntm_protect_streak=True))
        self.assertEqual(substitute_board_streak(
            1, None, dp_limit_times=1, trailing_limit_count=3,
            last_gap=5, ntm_gap_max=3, ntm_protect_streak=True), 1)
        # 未开启保护时 streak>=2 仍受组合规则约束（003001 型保留排除）
        self.assertIsNone(substitute_board_streak(
            2, None, dp_limit_times=2, trailing_limit_count=3,
            last_gap=1, ntm_gap_max=3, ntm_protect_streak=False))


class StripInjectTest(unittest.TestCase):
    def test_strip_kpl_columns(self) -> None:
        frame = pd.DataFrame([source_row("600000.SH")])
        out = strip_kpl_columns(frame)
        self.assertIsNone(out.loc[0, "kpl_tags"])
        self.assertIsNone(out.loc[0, "kpl_statuses"])
        self.assertEqual(out.loc[0, "ll_limit"], "U")
        self.assertEqual(out.loc[0, "ll_limit_times"], "1")

    def test_inject_substitute_streaks(self) -> None:
        frame = pd.DataFrame([
            source_row("600001.SH", ll_limit_times="2"),
            source_row("600002.SH", ll_limit_times=None, ll_up_stat="2/2"),
            source_row("600003.SH", ll_limit_times=None, ll_up_stat=None),
        ])
        out = inject_substitute_streaks(frame)
        self.assertEqual(out.loc[0, "kpl_statuses"], ["2连板"])
        self.assertEqual(out.loc[1, "kpl_statuses"], ["2连板"])
        self.assertIsNone(out.loc[2, "kpl_statuses"])

    def test_inject_with_maps_excludes_broken_pattern(self) -> None:
        frame = pd.DataFrame([
            source_row("600001.SH"),   # N天M板：窗口 2 次 > 连板 1
            source_row("600002.SH"),   # 真首板：窗口 1 == 连板 1
        ])
        out = inject_substitute_streaks(
            frame,
            dp_limit_times_map={"600001.SH": 1, "600002.SH": 1},
            trailing_count_map={"600001.SH": 2, "600002.SH": 1},
        )
        self.assertIsNone(out.loc[0, "kpl_statuses"])
        self.assertEqual(out.loc[1, "kpl_statuses"], ["1连板"])

    def test_inject_with_gap_rule(self) -> None:
        frame = pd.DataFrame([
            source_row("600001.SH"),   # trailing=2>1 且 gap=2<=3 → 排除
            source_row("600002.SH"),   # trailing=2>1 但 gap=5>3 → 保留
            source_row("600003.SH"),   # trailing=1==连板 → 保留
        ])
        out = inject_substitute_streaks(
            frame,
            dp_limit_times_map={"600001.SH": 1, "600002.SH": 1,
                                "600003.SH": 1},
            trailing_count_map={"600001.SH": 2, "600002.SH": 2,
                                "600003.SH": 1},
            last_gap_map={"600001.SH": 2, "600002.SH": 5},
            ntm_gap_max=3,
        )
        self.assertIsNone(out.loc[0, "kpl_statuses"])
        self.assertEqual(out.loc[1, "kpl_statuses"], ["1连板"])
        self.assertEqual(out.loc[2, "kpl_statuses"], ["1连板"])

    def test_inject_dp_fallback_does_not_override_ntm_exclusion(self) -> None:
        # 规则排除（gap==2 型 3天2板）不得被 dp 兜底注入为首板
        frame = pd.DataFrame([source_row("600001.SH", ll_limit_times="1")])
        out = inject_substitute_streaks(
            frame,
            dp_limit_times_map={"600001.SH": 1},
            last_gap_map={"600001.SH": 2},
            ntm_mode="run-window",
            dp_is_limit_codes={"600001.SH"},
        )
        self.assertIsNone(out.loc[0, "kpl_statuses"])

    def test_inject_dp_fallback_rescues_unparseable(self) -> None:
        # 三源全空但日线确认涨停 → 兜底首板（避免整行消失）
        frame = pd.DataFrame([
            source_row("600002.SH", ll_limit_times=None, ll_up_stat=None)])
        out = inject_substitute_streaks(
            frame,
            dp_limit_times_map={"600002.SH": None},
            ntm_mode="run-window",
            dp_is_limit_codes={"600002.SH"},
        )
        self.assertEqual(out.loc[0, "kpl_statuses"], ["1连板"])

    def test_build_substitute_drops_kpl_only_rows(self) -> None:
        rows = [
            source_row("600001.SH"),
            {"trade_date": "20260101", "ts_code": "600099.SH",
             "ll_limit": None},
        ]
        frame = pd.DataFrame(rows)
        out = build_substitute_event_source(frame)
        self.assertEqual(len(out), 1)
        self.assertEqual(out.loc[0, "ts_code"], "600001.SH")
        self.assertEqual(out.loc[0, "kpl_statuses"], ["1连板"])
        self.assertIsNone(out.loc[0, "kpl_tags"])

    def test_apply_kpl_absent_overrides(self) -> None:
        frame = pd.DataFrame([{"trade_date": "20260101", "ts_code": "600000.SH",
                               "source_gap": True, "event_conflict": False}])
        out = apply_kpl_absent_overrides(frame)
        self.assertFalse(bool(out.loc[0, "source_gap"]))
        self.assertFalse(bool(out.loc[0, "event_conflict"]))

    def test_substitute_event_frame(self) -> None:
        rows = [
            source_row("600001.SH", ll_limit_times="1"),
            source_row("600002.SH", ll_limit_times="2"),
            {"trade_date": "20260101", "ts_code": "600099.SH",
             "ll_limit": "D", "ll_limit_times": "1", "ll_first_time": "100000",
             "ll_fd_amount": "1", "ll_amount": "2"},
        ]
        sub = build_substitute_event_source(pd.DataFrame(rows))
        frame = substitute_event_frame(sub)
        self.assertEqual(len(frame), 3)
        u = frame[frame["ts_code"] == "600001.SH"].iloc[0]
        self.assertEqual(u["tag"], "涨停")
        self.assertEqual(u["status"], "1连板")
        self.assertEqual(u["lu_time"], "100000")
        self.assertEqual(u["bid_amount"], "100000000")
        d = frame[frame["ts_code"] == "600099.SH"].iloc[0]
        self.assertEqual(d["tag"], "跌停")

    def test_substitute_event_frame_dp_has_u_fill(self) -> None:
        rows = [source_row("600001.SH", ll_limit_times="1")]
        sub = build_substitute_event_source(pd.DataFrame(rows))
        day_prices = pd.DataFrame([
            {"trade_date": "20260101", "ts_code": "600001.SH",
             "close": 11.0, "up_limit": 11.0, "limit_times": 1},
            {"trade_date": "20260101", "ts_code": "600002.SH",
             "close": 11.0, "up_limit": 11.0, "limit_times": 2},
            {"trade_date": "20260101", "ts_code": "600003.SH",
             "close": 10.5, "up_limit": 11.0, "limit_times": 1},
        ])
        frame = substitute_event_frame(
            sub,
            day_prices=day_prices,
            dp_limit_times_map={"600001.SH": 1, "600002.SH": 2,
                                "600003.SH": 1},
            ntm_gap_max=None,
            fill_has_u_from_dp=True,
            trade_date="20260101",
        )
        self.assertEqual(len(frame), 2)  # ll 行 600001 + dp 补齐 600002
        u1 = frame[frame["ts_code"] == "600001.SH"].iloc[0]
        self.assertEqual(u1["status"], "1连板")  # 已有 ll 行不重复补齐
        u2 = frame[frame["ts_code"] == "600002.SH"].iloc[0]
        self.assertEqual(u2["tag"], "涨停")
        self.assertEqual(u2["status"], "2连板")
        self.assertTrue((frame["ts_code"] != "600003.SH").all())


class ClassifyRowDiffTest(unittest.TestCase):
    def _row(self, **overrides: object) -> dict:
        base = {
            "board_streak": 1, "layer": "L1", "excluded": False,
            "is_sel_f4": True, "theme_diffusion_ge3": True,
            "theme_leader": False, "max_is_top3_u_member": False,
            "one_word_t_open": False, "exclude_reasons": "",
        }
        base.update(overrides)
        return base

    def test_agree(self) -> None:
        row = self._row()
        self.assertEqual(classify_row_diff(row, dict(row)), "agree")

    def test_streak(self) -> None:
        self.assertEqual(
            classify_row_diff(self._row(board_streak=1),
                              self._row(board_streak=2)),
            "streak")

    def test_inclusion_source_gap(self) -> None:
        self.assertEqual(
            classify_row_diff(
                self._row(excluded=True, exclude_reasons="source_gap"),
                self._row()),
            "inclusion_source_gap")

    def test_inclusion_conflict(self) -> None:
        self.assertEqual(
            classify_row_diff(
                self._row(excluded=True, exclude_reasons="event_conflict"),
                self._row()),
            "inclusion_conflict")

    def test_concept_flip(self) -> None:
        self.assertEqual(
            classify_row_diff(self._row(theme_leader=False),
                              self._row(theme_leader=True)),
            "concept")

    def test_row_missing(self) -> None:
        self.assertEqual(classify_row_diff(None, self._row()), "row_missing")

    def test_kpl_only_row(self) -> None:
        orig = self._row(excluded=True,
                         exclude_reasons="missing_authoritative_limit_list_d")
        self.assertEqual(classify_row_diff(orig, None), "kpl_only_row")


class EndToEndParityTest(unittest.TestCase):
    """端到端：A 股在完整口径 kpl status='3天2板'（解析 None → 不入池），
    替代口径 ll_limit_times=1（L1 入池）→ 信号级差异 {A}，且可分类。"""

    def test_three_day_two_board_edge(self) -> None:
        rows = [
            source_row("600001.SH", ll_limit_times="1",
                       kpl_tags=["涨停"], kpl_statuses=["3天2板"]),
            source_row("600002.SH", ll_limit_times="1",
                       kpl_tags=["涨停"], kpl_statuses=["首板"]),
            source_row("600003.SH", ll_limit_times="1",
                       kpl_tags=["涨停"], kpl_statuses=["首板"]),
        ]
        orig_source = pd.DataFrame(rows)
        sub_source = build_substitute_event_source(orig_source)
        orig_events = event_rows_to_normalized(orig_source)
        sub_events = apply_kpl_absent_overrides(
            event_rows_to_normalized(sub_source))

        day_prices = pd.DataFrame([
            {"trade_date": "20260101", "ts_code": "600001.SH",
             "amount": 1e9, "open": 10.0, "low": 9.9, "high": 10.5,
             "close": 11.0, "pre_close": 10.0, "pct_chg": 10.0,
             "vol": 1e7, "limit_times": 1, "up_limit": 11.0},
            {"trade_date": "20260101", "ts_code": "600002.SH",
             "amount": 1e9, "open": 10.0, "low": 9.9, "high": 10.5,
             "close": 11.0, "pre_close": 10.0, "pct_chg": 10.0,
             "vol": 1e7, "limit_times": 1, "up_limit": 11.0},
            {"trade_date": "20260101", "ts_code": "600003.SH",
             "amount": 1e9, "open": 10.0, "low": 9.9, "high": 10.5,
             "close": 11.0, "pre_close": 10.0, "pct_chg": 10.0,
             "vol": 1e7, "limit_times": 1, "up_limit": 11.0},
        ])
        basic_info = pd.DataFrame([
            {"ts_code": "600001.SH", "name": "测试A", "market": "主板",
             "list_date": "20100101"},
            {"ts_code": "600002.SH", "name": "测试B", "market": "主板",
             "list_date": "20100101"},
            {"ts_code": "600003.SH", "name": "测试C", "market": "主板",
             "list_date": "20100101"},
        ]).set_index("ts_code")
        concept_frame = pd.DataFrame([
            {"trade_date": "20260101", "ts_code": "C1", "name": "测试概念",
             "con_code": "600001.SH", "hot_num": 1},
            {"trade_date": "20260101", "ts_code": "C1", "name": "测试概念",
             "con_code": "600002.SH", "hot_num": 1},
            {"trade_date": "20260101", "ts_code": "C1", "name": "测试概念",
             "con_code": "600003.SH", "hot_num": 1},
        ])

        orig_frame = assemble_day_signal(
            orig_events, set(), 0, {}, pd.DataFrame(),
            day_prices, basic_info, 0.5, "range", selection="main",
        )
        sub_frame = assemble_day_signal(
            sub_events, set(), 0, {}, pd.DataFrame(),
            day_prices, basic_info, 0.5, "range", selection="main",
        )

        # 完整口径：A（3天2板）不入池；替代口径：A 以 L1 入池
        self.assertNotIn("600001.SH", set(orig_frame["ts_code"]))
        self.assertIn("600001.SH", set(sub_frame["ts_code"]))
        a_row = sub_frame[sub_frame["ts_code"] == "600001.SH"].iloc[0]
        self.assertEqual(int(a_row["board_streak"]), 1)
        self.assertEqual(a_row["layer"], "L1")

        # 行差异分类：A = row_missing（orig 无该行）
        orig = orig_frame.set_index(["trade_date", "ts_code"])
        sub = sub_frame.set_index(["trade_date", "ts_code"])
        self.assertEqual(
            classify_row_diff(orig.loc["600001.SH"] if False else None,
                              sub.loc[("20260101", "600001.SH")]),
            "row_missing")

        # 其余两股一致
        for code in ("600002.SH", "600003.SH"):
            self.assertEqual(
                classify_row_diff(orig.loc[("20260101", code)],
                                  sub.loc[("20260101", code)]),
                "agree")


if __name__ == "__main__":
    unittest.main()
