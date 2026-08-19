"""对拍验证：kpl_list 缺席替代口径 vs 完整口径（信号级一致性，只读）。

背景：kpl_list（开盘啦涨停池）在 T 日晚经常缺席、次日早上才补发，导致
"T 收盘后无法产出当日策略"。本脚本验证替代口径 —— T 晚仅用
raw_limit_list_d + daily_price + raw_kpl_concept_cons + index_daily +
stock_basic + stock_moneyflow —— 能否与完整口径（再加 raw_kpl_list）
产出逐字段一致的策略信号（M6 v2 判定线、S2-6 A1/a2/a3/a4/b1、S2-7 BC1）。

替代口径的显式语义（相对完整口径的全部改动，见 docstring 底部"差异类"）：
  1. 事件分类 U/D/Z 直接取 raw_limit_list_d.limit（权威源；kpl 仅交叉校验）；
  2. 连板数优先级 daily_price.limit_times（日更重算、含今日）→
     ll_limit_times（连续涨停天数，Tushare 官方）→ ll_up_stat 'N/M'(N==M)
     （与冻结 board_streak_from_event 回退语义一致）；
  3. N天M板 排除：默认近 13 交易日涨停次数>连板数 → None（冻结口径不入池）；
     --ntm-gap-max N 切换为组合规则（次数>连板数 且 last_gap<=N）；
     --ntm-protect-streak 保护真连板（连板数>=2 跳过排除）；
  4. kpl 缺席视为设计内：source_gap 置 False（原口径 = 数据缺口硬排除）；
     event_conflict / attribute_conflict / name_variant 等交叉审计字段
     在 kpl 缺席时恒为 False（无校验对象），替代口径按 False 计入；
  5. 概念层事件事实（has_u/has_d/has_z、board_streak）由 limit_list_d
     重建；--concept-has-u-dp 再以日线 is_limit（close>=up_limit-0.01）
     全市场补齐 has_u（kpl-only 股票，has_u 三源已证 dp 全覆盖 kpl）；
     kpl_list.theme / lu_time / bid_amount / limit_order / lu_limit_order
     不进入任何判定字段（仅输出/诊断），替代口径不产出。

运行：venv/bin/python scripts/crossval_kpl_substitute.py --database stock_db
      [--start-date 20250116] [--end-date YYYYMMDD] [--lines a1,m6]
      [--ntm-gap-max N] [--ntm-protect-streak] [--concept-has-u-dp]
      [--theme-sub]
--theme-sub：切换对拍对象为「题材重建 vs 完整口径」——sub 侧事件层与完整口径
完全相同，仅概念层改用 kpl_list.theme 重建（theme 多值拆分，成员=tag=涨停，
hot_num 置 0）；逐候选对比 theme_leader/theme_diffusion_ge3 及 a1–b1/m6 信号，
量化题材源切换对判定线的实际影响（不含 bc1）。
输出：控制台汇总 + reports/crossval_kpl_substitute_<start>_<end>_<ts>.json
      + reports/crossval_kpl_substitute_diffs_<start>_<end>_<ts>.csv
数据库写入：0 行；只读事务。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from probe_kpl_theme_rebuild import split_themes  # noqa: E402
from board_ladder_v2 import board_streak_from_event  # noqa: E402
from fill_m6_trades import main_l1_f4_signal_mask  # noqa: E402
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from m6_daily_signal import (  # noqa: E402
    assemble_day_signal,
    concept_theme_features,
    event_rows_to_normalized,
    fmt,
    latest_trading_day,
    load_concept_sources,
    load_day_prices,
    load_event_sources,
    load_sh_index,
    load_stock_basic,
    sh_cum20_single,
    to_float,
)
from s2_6_daily_signal import add_a_line_markers, apply_selection  # noqa: E402
from s2_7_daily_signal import (  # noqa: E402
    add_bc1_markers,
    apply_selection_bc1,
    concept_share_delta_map,
    load_lg_imbalance,
)
from walk_forward import market_state  # noqa: E402
from walk_forward_s2 import load_contract as load_s2_contract  # noqa: E402

S2_CONTRACT = load_s2_contract()

LL_TAG_TO_KPL = {"U": "涨停", "D": "跌停", "Z": "炸板"}
KPL_PREFIX = "kpl_"
LINES = ("a1", "a2", "a3", "a4", "b1", "bc1", "m6")
DECISION_COLUMNS = (
    "board_streak", "layer", "excluded", "is_sel_f4",
    "theme_diffusion_ge3", "theme_leader", "max_is_top3_u_member",
    "one_word_t_open",
)
DAY_COLUMNS = ("market_state", "sentiment", "max_board_height")
DEFAULT_MIN_CONSISTENCY = 0.95
UP_STAT_RE = re.compile(r"^(\d+)/(\d+)$")


# ---------------------------------------------------------------------------
# 替代口径纯函数（可离线测试）
# ---------------------------------------------------------------------------

def _pos_int(value: Any) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number >= 1 and float(number).is_integer():
        return int(number)
    return None


def ntm_run_window_exclude(
    streak: int, last_gap: Any = None, recent_boards: Any = None,
    trailing_limit_count: Any = None,
) -> bool:
    """run-window 模式 N天M板 排除判定（形态串实证，v3 收紧）。

    s==1（今日新板）：
      * gap==2（形态 B.B）：实测 kpl 几乎全判 "3天2板"(NTM) 排除（Aug6w
        78 NTM vs 3 首板），无条件排除；002122 型（trail=6 首板）属极少数
        个案，按误排接受。
      * gap==3：稀疏（trail<=3，kpl "4天2板"/"5天3板"）排除；trail>=4
        （603106/603228 型）kpl 判 "首板"，保留。
      * gap>=4：kpl "首板"，保留。
    s>=2（连板延续）：仅当连板段之前 2 个交易日内还有一板（近 s+3 日内
    板数 > s）且 trail<5 时排除——601858(5天3板,trail=3)/002552(4天3板,
    trail=3) 排除，002900(2连板,trail=5)/002691(2连板,trail=9) 保护；
    trail>=5 的 NTM 行（002827 型）多为 orig 其他原因排除，保留无害。
    recent_boards 缺失视为不排除（保护真连板）。
    """
    def trail_ge(threshold: int) -> bool:
        if trailing_limit_count is None:
            return False
        try:
            return int(trailing_limit_count) >= threshold
        except (TypeError, ValueError):
            return False

    if streak == 1:
        gap = _pos_int(last_gap)
        if gap == 2:
            return True
        if gap == 3:
            return not trail_ge(4)
        return False
    if streak >= 2:
        if recent_boards is None:
            return False
        try:
            has_extra = int(recent_boards) > streak
        except (TypeError, ValueError):
            return False
        return has_extra and not trail_ge(5)
    return False


def substitute_board_streak(
    ll_limit_times: Any, ll_up_stat: Any,
    dp_limit_times: Any = None,
    trailing_limit_count: Any = None,
    last_gap: Any = None,
    ntm_gap_max: int | None = None,
    ntm_protect_streak: bool = False,
    ntm_mode: str = "comb",
    recent_boards: Any = None,
) -> int | None:
    """替代口径连板数（忠实冻结语义）。

    连板来源优先级：daily_price.limit_times（日更管线按 close>=up_limit-0.01
    重算、含今日，与 kpl 'N连板' 同义）→ ll_limit_times（Tushare 原始连续
    涨停天数）→ ll_up_stat 'N/M'(N==M)（冻结回退）。
    N天M板 排除（由 ntm_gap_max 决定模式）：
      * ntm_gap_max 为 None（默认）：近 window 个交易日内涨停次数 >
        连续连板数 → 冻结口径 board_streak_from_event 解析为 None
        （N天M板 不入池），替代口径同样返回 None。trailing_limit_count
        未提供（None）时不排除。
      * ntm_gap_max 给定（组合规则）：排除 ⇔ trailing_limit_count >
        连板数 且 last_gap <= ntm_gap_max。真连板（次数==连板数）永不误排；
        间隔较久再涨停的首板（last_gap > N）救回；"N天M板 且最近活跃"
        （如 4天3板、dp=2 的 003001.SZ）仍排除。trailing 缺失视为不排除。
      * ntm_protect_streak=True 时，连板数 >= 2（今日为连续涨停延续）跳过
        N天M板 排除——覆盖 "2连板 但近 13 日多次涨停"（如 000533.SZ 6/9、
        605179.SH 8/12）这类 kpl 判 N连板、次数规则误排的行。
    """
    streak = _pos_int(dp_limit_times)
    if streak is None:
        streak = _pos_int(ll_limit_times)
    if streak is None and ll_up_stat is not None:
        match = UP_STAT_RE.match(str(ll_up_stat).strip())
        if match and int(match.group(1)) == int(match.group(2)):
            streak = int(match.group(1))
    if streak is None:
        return None
    if ntm_mode == "run-window":
        if ntm_run_window_exclude(
                streak, last_gap, recent_boards, trailing_limit_count):
            return None
        return streak
    if trailing_limit_count is not None:
        try:
            total = int(trailing_limit_count)
        except (TypeError, ValueError):
            total = 0
    else:
        total = 0
    if ntm_gap_max is not None:
        if ntm_protect_streak and streak >= 2:
            return streak
        gap = _pos_int(last_gap)
        if total > streak and gap is not None and gap <= int(ntm_gap_max):
            return None
        return streak
    if total > streak:
        return None
    return streak


def strip_kpl_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """清空全部 kpl_* 列（kpl 缺席 → 事件源只剩 limit_list_d 权威行字段）。"""
    out = frame.copy()
    for column in [c for c in out.columns if str(c).startswith(KPL_PREFIX)]:
        out[column] = None
    return out


def _recent_boards_for(pattern: str | None, streak: int | None) -> int | None:
    """run-window 模式：近 streak+3 个交易日内板数（形态串 B/. 计数）。

    pattern 缺失或 streak 不可用 → None（视为不排除，保护真连板）。
    """
    if pattern is None or streak is None:
        return None
    window = pattern[-min(len(pattern), streak + 3):]
    return int(window.count("B"))


def inject_substitute_streaks(
    frame: pd.DataFrame,
    dp_limit_times_map: dict[str, int | None] | None = None,
    trailing_count_map: dict[str, int | None] | None = None,
    last_gap_map: dict[str, int | None] | None = None,
    ntm_gap_max: int | None = None,
    ntm_protect_streak: bool = False,
    ntm_mode: str = "comb",
    pattern_map: dict[str, str] | None = None,
    dp_is_limit_codes: set[str] | None = None,
) -> pd.DataFrame:
    """按替代连板数填充 kpl_statuses（"N连板"），供冻结 pipeline 解析。

    dp_limit_times_map：当日 daily_price.limit_times（连板主来源）；
    trailing_count_map：近 window 交易日涨停次数（N天M板 次数排除）；
    last_gap_map + ntm_gap_max：N天M板 gap 排除（last_gap <= ntm_gap_max）；
    ntm_mode="run-window"：改用 run-window 规则（pattern_map 提供形态串）。
    """
    out = frame.copy()
    statuses: list[list[str] | None] = []
    for _, row in out.iterrows():
        code = str(row["ts_code"])
        dp_lt = (dp_limit_times_map or {}).get(code)
        # run-window 需要先得到连板数 s 才能取近 s+3 日窗口
        base_streak = _pos_int(dp_lt)
        if base_streak is None:
            base_streak = _pos_int(row.get("ll_limit_times"))
        if base_streak is None and row.get("ll_up_stat") is not None:
            match = UP_STAT_RE.match(str(row.get("ll_up_stat")).strip())
            if match and int(match.group(1)) == int(match.group(2)):
                base_streak = int(match.group(1))
        streak = substitute_board_streak(
            row.get("ll_limit_times"), row.get("ll_up_stat"), dp_lt,
            (trailing_count_map or {}).get(code),
            (last_gap_map or {}).get(code),
            ntm_gap_max,
            ntm_protect_streak,
            ntm_mode,
            _recent_boards_for((pattern_map or {}).get(code), base_streak),
        )
        if (streak is None and base_streak is None
                and dp_is_limit_codes is not None
                and code in dp_is_limit_codes):
            # 三源全空但日线确认今日涨停（close>=up_limit-0.01）：
            # 兜底判首板，避免整行从替代池消失（kpl 侧多为 首板/2连板）。
            # 注意：仅限"无任何来源可解析"，N天M板 规则排除的行不得兜底。
            streak = 1
        statuses.append([f"{streak}连板"] if streak is not None else None)
    out["kpl_statuses"] = statuses
    return out


def build_substitute_event_source(
    orig_source: pd.DataFrame,
    dp_limit_times_map: dict[str, int | None] | None = None,
    trailing_count_map: dict[str, int | None] | None = None,
    last_gap_map: dict[str, int | None] | None = None,
    ntm_gap_max: int | None = None,
    ntm_protect_streak: bool = False,
    ntm_mode: str = "comb",
    pattern_map: dict[str, str] | None = None,
    dp_is_limit_codes: set[str] | None = None,
) -> pd.DataFrame:
    """替代口径事件源：只保留 limit_list_d 权威行（U/D/Z），剥离 kpl 列，
    注入替代连板数（含 N天M板 排除）。kpl-only 行（ll 缺失）在替代口径
    不存在，直接丢弃。"""
    out = strip_kpl_columns(orig_source)
    out = out[out["ll_limit"].isin({"U", "D", "Z"})].copy()
    out = inject_substitute_streaks(
        out, dp_limit_times_map, trailing_count_map,
        last_gap_map, ntm_gap_max, ntm_protect_streak,
        ntm_mode, pattern_map, dp_is_limit_codes,
    )
    return out.reset_index(drop=True)


def apply_kpl_absent_overrides(events: pd.DataFrame) -> pd.DataFrame:
    """kpl 缺席设计内语义：source_gap 从"数据缺口硬排除"降级为
    "设计内不校验"。其余审计列（event_conflict / attribute_conflict /
    name_variant）在 kpl 缺席时由 normalize_record 恒置 False，无需改动。"""
    out = events.copy()
    out["source_gap"] = False
    return out


EVENT_FRAME_COLUMNS = [
    "trade_date", "ts_code", "tag", "lu_time", "bid_amount",
    "status", "limit_order", "lu_limit_order", "theme",
]


def dp_is_limit_codes(day_prices: pd.DataFrame) -> list[str]:
    """全市场日线 is_limit（close >= up_limit - 0.01，与日更管线同口径）。"""
    out: list[str] = []
    for _, row in day_prices.iterrows():
        up_limit = row.get("up_limit")
        close = row.get("close")
        if up_limit is None or close is None:
            continue
        if float(close) >= float(up_limit) - 0.01:
            out.append(str(row["ts_code"]))
    return out


def build_dp_has_u_event_rows(
    day_prices: pd.DataFrame,
    dp_limit_times_map: dict[str, int | None] | None = None,
    trailing_count_map: dict[str, int | None] | None = None,
    last_gap_map: dict[str, int | None] | None = None,
    ntm_gap_max: int | None = None,
    ntm_protect_streak: bool = False,
    ntm_mode: str = "comb",
    pattern_map: dict[str, str] | None = None,
    existing_codes: set[str] | None = None,
    trade_date: str = "",
) -> list[dict[str, Any]]:
    """为概念层补齐全市场 has_u：日线 is_limit 但不在 limit_list_d U 集
    （kpl-only 股票）的行。status 取替代连板数（N天M板 → ""，与冻结口径
    board_streak=None 一致），lu_time/bid_amount 无替代置空。"""
    existing = existing_codes or set()
    rows: list[dict[str, Any]] = []
    for code in dp_is_limit_codes(day_prices):
        if code in existing:
            continue
        dp_lt = (dp_limit_times_map or {}).get(code)
        streak = substitute_board_streak(
            None, None,
            dp_limit_times=dp_lt,
            trailing_limit_count=(trailing_count_map or {}).get(code),
            last_gap=(last_gap_map or {}).get(code),
            ntm_gap_max=ntm_gap_max,
            ntm_protect_streak=ntm_protect_streak,
            ntm_mode=ntm_mode,
            recent_boards=_recent_boards_for(
                (pattern_map or {}).get(code), _pos_int(dp_lt)),
        )
        if streak is None and dp_lt is None:
            # dp-only 补齐行已确认今日涨停（is_limit），连板字段仍缺失时
            # 兜底判首板；N天M板 规则排除（dp_lt 存在但 streak=None）不兜底。
            streak = 1
        if streak is None:
            status = ""
        elif streak == 1:
            status = "首板"
        else:
            status = f"{streak}连板"
        rows.append({
            "trade_date": trade_date, "ts_code": code, "tag": "涨停",
            "lu_time": "", "bid_amount": "", "status": status,
            "limit_order": None, "lu_limit_order": None, "theme": None,
        })
    return rows


def substitute_event_frame(
    source: pd.DataFrame,
    day_prices: pd.DataFrame | None = None,
    dp_limit_times_map: dict[str, int | None] | None = None,
    trailing_count_map: dict[str, int | None] | None = None,
    last_gap_map: dict[str, int | None] | None = None,
    ntm_gap_max: int | None = None,
    ntm_protect_streak: bool = False,
    ntm_mode: str = "comb",
    pattern_map: dict[str, str] | None = None,
    fill_has_u_from_dp: bool = False,
    trade_date: str | None = None,
) -> pd.DataFrame:
    """概念层替代事件事实：由 limit_list_d 行重建（tag=U/D/Z→kpl 标签，
    status=注入的连板数，lu_time/bid_amount 取 limit_list_d 首封时间/封单；
    limit_order/lu_limit_order/theme 无替代，置 None——均不进入判定）。
    fill_has_u_from_dp=True 时，再以日线 is_limit 全市场补齐 has_u
    （kpl-only 股票影响题材扩散/领涨/热度的口径差异）。trade_date 为
    dp 补齐行的日期（缺省取 source 首行，再取 day_prices）。"""
    rows: list[dict[str, Any]] = []
    for _, row in source.iterrows():
        tag = LL_TAG_TO_KPL.get(str(row.get("ll_limit") or "").strip())
        if tag is None:
            continue
        statuses = row.get("kpl_statuses") or []
        status = str(statuses[0]) if isinstance(statuses, list) and statuses else ""
        rows.append({
            "trade_date": str(row["trade_date"]),
            "ts_code": str(row["ts_code"]),
            "tag": tag,
            "lu_time": "" if row.get("ll_first_time") is None else str(row["ll_first_time"]),
            "bid_amount": "" if row.get("ll_fd_amount") is None else str(row["ll_fd_amount"]),
            "status": status,
            "limit_order": None,
            "lu_limit_order": None,
            "theme": None,
        })
    if fill_has_u_from_dp and day_prices is not None and len(day_prices):
        if trade_date is None:
            trade_date = (
                str(source["trade_date"].iloc[0])
                if len(source) and source["trade_date"].iloc[0] is not None
                else str(day_prices["trade_date"].iloc[0])
            )
        # 只排除“本补齐日已有 ll 行”的股票；昨日 ll 行不挡今日 kpl-only 股
        existing = {
            str(row["ts_code"]) for row in rows
            if str(row.get("trade_date")) == str(trade_date)
        }
        rows.extend(build_dp_has_u_event_rows(
            day_prices,
            dp_limit_times_map=dp_limit_times_map,
            trailing_count_map=trailing_count_map,
            last_gap_map=last_gap_map,
            ntm_gap_max=ntm_gap_max,
            ntm_protect_streak=ntm_protect_streak,
            ntm_mode=ntm_mode,
            pattern_map=pattern_map,
            existing_codes=existing,
            trade_date=trade_date,
        ))
    return pd.DataFrame(rows, columns=EVENT_FRAME_COLUMNS)


def load_trailing_limit_counts(
    conn: Any, trade_date: str, codes: list[str],
    window_days: list[str],
) -> dict[str, int]:
    """近 window 个交易日内每只股票涨停次数（close >= up_limit - 0.01，
    与日更管线 is_limit 重算同口径）；只查目标代码，避免全市场历史扫描。"""
    if not codes or not window_days:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, close, up_limit FROM daily_price "
        "WHERE trade_date = ANY(:days) AND ts_code = ANY(:codes)"
    ), {"days": window_days, "codes": codes}).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        up_limit = row.up_limit
        close = row.close
        if up_limit is None or close is None:
            continue
        if float(close) >= float(up_limit) - 0.01:
            code = str(row.ts_code)
            counts[code] = counts.get(code, 0) + 1
    return counts


def load_last_gap(
    conn: Any, trade_date: str, codes: list[str],
    window_days: list[str],
) -> dict[str, int]:
    """最近一次非当日涨停距今的交易日数（仅当日之前；window 内无 → 不入
    dict，gap 规则视为保留）。"""
    if not codes or not window_days:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, trade_date, close, up_limit FROM daily_price "
        "WHERE trade_date = ANY(:days) AND ts_code = ANY(:codes) "
        "AND trade_date < :today"
    ), {"days": window_days, "codes": codes, "today": trade_date}).fetchall()
    index = {day: i for i, day in enumerate(window_days)}
    out: dict[str, int] = {}
    for row in rows:
        up_limit = row.up_limit
        close = row.close
        if up_limit is None or close is None:
            continue
        if float(close) >= float(up_limit) - 0.01:
            code = str(row.ts_code)
            gap = index[trade_date] - index.get(str(row.trade_date), index[trade_date])
            if gap > 0:
                old = out.get(code)
                if old is None or gap < old:
                    out[code] = gap
    return out


def load_limit_pattern(
    conn: Any, trade_date: str, codes: list[str],
    window_days: list[str],
) -> dict[str, str]:
    """近 window 个交易日的逐日涨停形态串（B=涨停 close>=up_limit-0.01，
    .=未涨停；按 window_days 顺序，最后一个字符=当日）。"""
    if not codes or not window_days:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, trade_date, close, up_limit FROM daily_price "
        "WHERE trade_date = ANY(:days) AND ts_code = ANY(:codes)"
    ), {"days": window_days, "codes": codes}).fetchall()
    index = {d: i for i, d in enumerate(window_days)}
    out: dict[str, list[str]] = {
        code: ["."] * len(window_days) for code in codes
    }
    for row in rows:
        if row.up_limit is None or row.close is None:
            continue
        if float(row.close) >= float(row.up_limit) - 0.01:
            code = str(row.ts_code)
            i = index.get(str(row.trade_date))
            if i is not None:
                out[code][i] = "B"
    return {code: "".join(chars) for code, chars in out.items()}


# ---------------------------------------------------------------------------
# 信号装配（复用冻结 pipeline，只读）
# ---------------------------------------------------------------------------

THEME_CONCEPT_COLUMNS = ("trade_date", "ts_code", "name", "con_code",
                          "hot_num")


def theme_concept_frame(event_frame: pd.DataFrame) -> pd.DataFrame:
    """用 kpl_list.theme 重建概念层帧（题材=概念，成员=tag=涨停 的股票）。

    event_frame 为 raw_kpl_list 当日帧（load_concept_sources 输出，含
    tag/theme）；theme 多值拆分后每只涨停股按其每个题材各记一行；hot_num
    无源端（置 0——A线/M6 判定不用 hot_num，仅 max_hot_num 记录列）。
    """
    required = {"trade_date", "ts_code", "tag", "theme"}
    if event_frame is None or event_frame.empty or not required.issubset(
            event_frame.columns):
        return pd.DataFrame(columns=list(THEME_CONCEPT_COLUMNS))
    up = event_frame[event_frame["tag"].eq("涨停")].copy()
    rows: list[dict[str, Any]] = []
    for _, row in up.iterrows():
        for theme in split_themes(row.get("theme")):
            rows.append({
                "trade_date": str(row["trade_date"]),
                "ts_code": theme,
                "name": theme,
                "con_code": str(row["ts_code"]),
                "hot_num": 0,
            })
    if not rows:
        return pd.DataFrame(columns=list(THEME_CONCEPT_COLUMNS))
    return pd.DataFrame(rows)


def candidate_keys_from(day_events: pd.DataFrame,
                        day_prices: pd.DataFrame) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    dp_index = day_prices.set_index("ts_code").index
    for _, event in day_events[day_events["event_type"] == "U"].iterrows():
        streak = board_streak_from_event(event)
        if streak is None or pd.isna(streak) or int(streak) > 4:
            continue
        code = str(event["ts_code"])
        if code in dp_index:
            keys.add((str(event["trade_date"]), code))
    return keys


def assemble_side_signals(
    conn: Any,
    day_events: pd.DataFrame,
    prev_first_board_codes: set[str],
    promotion_count: int,
    concept_frame: pd.DataFrame,
    event_frame: pd.DataFrame,
    concept_frame_prev: pd.DataFrame,
    event_frame_prev: pd.DataFrame,
    day_prices: pd.DataFrame,
    basic_info: pd.DataFrame,
    sh_index_pct: float | None,
    market_state_value: str,
    lines: tuple[str, ...],
) -> tuple[pd.DataFrame, dict[str, set[str]]]:
    """单侧（完整口径 / 替代口径）当日装配 → (信号帧, 各线可成交信号集)。"""
    candidate_keys = candidate_keys_from(day_events, day_prices)
    theme_leader_map, csd_group = concept_theme_features(
        concept_frame, event_frame, candidate_keys
    )
    frame = assemble_day_signal(
        day_events, prev_first_board_codes, promotion_count,
        theme_leader_map, csd_group, day_prices, basic_info,
        sh_index_pct, market_state_value, selection="main",
    )
    if "bc1" in lines:
        share_delta_map = concept_share_delta_map(
            concept_frame, event_frame, concept_frame_prev, event_frame_prev
        )
        lg_imb_map = load_lg_imbalance(
            conn, str(frame["trade_date"].iloc[0]),
            [code for _, code in candidate_keys],
        )
        frame = add_bc1_markers(frame, share_delta_map, lg_imb_map)
    else:
        frame = add_a_line_markers(frame)

    signals: dict[str, set[str]] = {}
    if "m6" in lines:
        mask = main_l1_f4_signal_mask(frame) & (
            ~frame["one_word_t_open"].astype(bool)
        )
        signals["m6"] = set(frame.loc[mask, "ts_code"])
    if "bc1" in lines:
        f = apply_selection_bc1(frame)
        signals["bc1"] = set(f.loc[f["is_signal"].astype(bool), "ts_code"])
    for line in lines:
        if line in ("m6", "bc1"):
            continue
        f = apply_selection(frame, line)
        signals[line] = set(f.loc[f["is_signal"].astype(bool), "ts_code"])
    return frame, signals


# ---------------------------------------------------------------------------
# 行级比较与差异分类
# ---------------------------------------------------------------------------

def _row(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, pd.Series):
        return value.to_dict()
    return value


def classify_row_diff(orig_row: Any, sub_row: Any) -> str:
    """逐行差异分类：agree / streak / inclusion_source_gap /
    inclusion_conflict / inclusion_streak_unparsed / inclusion_other /
    exclusion_reverse / row_missing / concept / other。"""
    o = _row(orig_row)
    s = _row(sub_row)
    if o is None or s is None:
        if (o is not None and s is None
                and "missing_authoritative_limit_list_d"
                in str(o.get("exclude_reasons") or "")):
            return "kpl_only_row"
        return "row_missing"
    if fmt(o.get("board_streak")) != fmt(s.get("board_streak")):
        return "streak"
    o_excluded = bool(o.get("excluded"))
    s_excluded = bool(s.get("excluded"))
    if o_excluded != s_excluded:
        if o_excluded and not s_excluded:
            reasons = str(o.get("exclude_reasons") or "")
            if "source_gap" in reasons:
                return "inclusion_source_gap"
            if "event_conflict" in reasons:
                return "inclusion_conflict"
            if "board_streak_unparsed" in reasons:
                return "inclusion_streak_unparsed"
            return "inclusion_other"
        return "exclusion_reverse"
    for column in DECISION_COLUMNS:
        if column in ("board_streak", "excluded"):
            continue
        if fmt(o.get(column)) != fmt(s.get(column)):
            if column in ("theme_diffusion_ge3", "theme_leader",
                          "max_is_top3_u_member"):
                return "concept"
            return "other"
    return "agree"


def compare_day_rows(
    orig_frame: pd.DataFrame, sub_frame: pd.DataFrame,
    orig_lookup: dict[tuple[str, str], dict[str, Any]] | None = None,
    sub_lookup: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """按 (trade_date, ts_code) 并集比较决策字段。

    返回 (差异行列表, 参与一致率的并集行数, kpl_only 行数)。
    kpl_only 行（orig 有、sub 无，orig 因 missing_authoritative_limit_list_d
    排除）在两种口径下都不可能成为信号，从一致率中剔除、单独计数。
    orig_lookup/sub_lookup：事件层诊断列（kpl_statuses_json/ll_up_stat）。
    """
    orig = orig_frame.set_index(["trade_date", "ts_code"])
    sub = sub_frame.set_index(["trade_date", "ts_code"])
    union = sorted(set(orig.index) | set(sub.index))
    diffs: list[dict[str, Any]] = []
    kpl_only = 0
    for key in union:
        o = orig.loc[key] if key in orig.index else None
        s = sub.loc[key] if key in sub.index else None
        cls = classify_row_diff(o, s)
        if cls == "kpl_only_row":
            kpl_only += 1
            continue
        if cls == "agree":
            continue
        o_ev = (orig_lookup or {}).get(key, {})
        s_ev = (sub_lookup or {}).get(key, {})
        diffs.append({
            "trade_date": str(key[0]),
            "ts_code": str(key[1]),
            "diff_class": cls,
            "orig_board_streak": fmt(o.get("board_streak")) if o is not None else "",
            "sub_board_streak": fmt(s.get("board_streak")) if s is not None else "",
            "orig_excluded": int(bool(o.get("excluded"))) if o is not None else "",
            "sub_excluded": int(bool(s.get("excluded"))) if s is not None else "",
            "orig_reasons": str(o.get("exclude_reasons") or "") if o is not None else "",
            "sub_reasons": str(s.get("exclude_reasons") or "") if s is not None else "",
            "orig_theme_leader": fmt(o.get("theme_leader")) if o is not None else "",
            "sub_theme_leader": fmt(s.get("theme_leader")) if s is not None else "",
            "orig_diffusion": fmt(o.get("theme_diffusion_ge3")) if o is not None else "",
            "sub_diffusion": fmt(s.get("theme_diffusion_ge3")) if s is not None else "",
            "orig_is_sel_f4": fmt(o.get("is_sel_f4")) if o is not None else "",
            "sub_is_sel_f4": fmt(s.get("is_sel_f4")) if s is not None else "",
            "orig_one_word": fmt(o.get("one_word_t_open")) if o is not None else "",
            "sub_one_word": fmt(s.get("one_word_t_open")) if s is not None else "",
            "orig_layer": fmt(o.get("layer")) if o is not None else "",
            "sub_layer": fmt(s.get("layer")) if s is not None else "",
            "orig_ll_limit_times": fmt(o_ev.get("ll_limit_times")),
            "sub_ll_limit_times": fmt(s_ev.get("ll_limit_times")),
            "orig_ll_up_stat": fmt(o_ev.get("ll_up_stat")),
            "orig_kpl_statuses": str(o_ev.get("kpl_statuses_json") or ""),
        })
    return diffs, len(union) - kpl_only, kpl_only


def compare_day_level(
    orig_frame: pd.DataFrame, sub_frame: pd.DataFrame
) -> dict[str, Any]:
    """日级字段（market_state/sentiment/max_board_height/seal_med）比较。"""
    out: dict[str, Any] = {"agree": True, "diffs": {}}
    for column in DAY_COLUMNS:
        o_val = orig_frame[column].dropna().iloc[0] if len(orig_frame) else None
        s_val = sub_frame[column].dropna().iloc[0] if len(sub_frame) else None
        if fmt(o_val) != fmt(s_val):
            out["agree"] = False
            out["diffs"][column] = {"orig": fmt(o_val), "sub": fmt(s_val)}
    for column in ("seal_med",):
        o_vals = sorted(fmt(v) for v in orig_frame[column].dropna().unique())
        s_vals = sorted(fmt(v) for v in sub_frame[column].dropna().unique())
        if o_vals != s_vals:
            out["agree"] = False
            out["diffs"][column] = {"orig": o_vals, "sub": s_vals}
    return out


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------

def summarize_signals(
    day_signal_results: list[dict[str, Any]], lines: tuple[str, ...],
    min_consistency: float,
) -> dict[str, Any]:
    """按线汇总日级/信号级一致性 + 门禁。"""
    summary: dict[str, Any] = {}
    for line in lines:
        days = [r for r in day_signal_results if line in r["signals"]]
        days_compared = len(days)
        days_agree = sum(1 for r in days if r["signals"][line]["agree"])
        union_signals = sum(r["signals"][line]["union"] for r in days)
        agree_signals = sum(r["signals"][line]["agree_count"] for r in days)
        day_rate = (days_agree / days_compared) if days_compared else None
        sig_rate = (agree_signals / union_signals) if union_signals else None
        vacuous = union_signals == 0
        summary[line] = {
            "days_compared": days_compared,
            "days_agree": days_agree,
            "day_agree_rate": round(day_rate, 6) if day_rate is not None else None,
            "union_signals": union_signals,
            "agree_signals": agree_signals,
            "signal_agree_rate": round(sig_rate, 6) if sig_rate is not None else None,
            "gate_pass": vacuous or (sig_rate is not None
                                     and sig_rate >= min_consistency),
            "vacuous": vacuous,
        }
    return summary


def render_console(
    report: dict[str, Any], min_consistency: float
) -> None:
    cov = report["coverage"]
    print(f"交易日 {cov['trading_days']} / 对拍日 {cov['parity_days']} / "
          f"kpl缺席演示日 {cov['kpl_missing_days']} / 跳过 {cov['skipped_days']}")
    print("口径：替代口径（T 晚仅 limit_list_d+daily_price+kpl_concept_cons+"
          "指数+moneyflow，kpl 缺席设计内）vs 完整口径；只读 0 写库")
    print(f"\n== 行级决策字段一致性（并集 U 行）==")
    row = report["row_level"]
    print(f"  并集行 n={row['union_rows']} / 一致 {row['agree_rows']} / "
          f"一致率={row['agree_rate']:.2%}"
          f"{' / kpl_only 良性行=' + str(row['kpl_only_rows']) if row.get('kpl_only_rows') else ''}")
    if row["diff_counts"]:
        parts = "  ".join(f"{k}={v}" for k, v in row["diff_counts"].items())
        print(f"  差异类：{parts}")
    print(f"\n== 信号级一致性（可成交口径，逐日逐股）==")
    for line, st in report["signal_level"].items():
        if st["days_compared"] == 0:
            print(f"  {line:<6} 无对拍日")
            continue
        day_rate = st["day_agree_rate"]
        sig_rate = st["signal_agree_rate"]
        if st.get("vacuous"):
            print(f"  {line:<6} 窗口内无信号样本（日一致 "
                  f"{st['days_agree']}/{st['days_compared']}，信号级 vacuous ✅）")
            continue
        gate = "✅" if st["gate_pass"] else "❌"
        day_str = f"{day_rate:.2%}" if day_rate is not None else "无对拍日"
        sig_str = f"{sig_rate:.2%}" if sig_rate is not None else "n/a"
        print(f"  {line:<6} 日一致 {st['days_agree']}/{st['days_compared']} "
              f"({day_str})  信号一致 {st['agree_signals']}/{st['union_signals']} "
              f"({sig_str})  门禁≥{min_consistency:.0%} {gate}")
    if report["day_level_diffs"]:
        print(f"\n  日级字段差异日数：{len(report['day_level_diffs'])}"
              f"（示例：{report['day_level_diffs'][:3]}）")
    examples = report["row_level"]["examples"]
    if examples:
        print("\n  差异示例（每类前 3 条）：")
        for cls, rows in examples.items():
            for row in rows[:3]:
                print(f"    [{cls}] {row['trade_date']} {row['ts_code']} "
                      f"orig={row['orig_board_streak']}/{row['orig_excluded']}"
                      f"({row['orig_reasons'][:40]}) "
                      f"sub={row['sub_board_streak']}/{row['sub_excluded']}")
    if report["demo_days"]:
        print(f"\n== kpl 缺席日（替代口径可产出，演示）==")
        for demo in report["demo_days"]:
            lines_str = "  ".join(
                f"{line}={len(v['signals'])}" for line, v in demo["lines"].items()
            )
            print(f"  {demo['trade_date']}  pool={demo['pool']} "
                  f"eligible={demo['eligible']}  {lines_str}")
            for line, v in demo["lines"].items():
                if v["signals"]:
                    print(f"    {line}: {','.join(sorted(v['signals']))}")
    conclusion = report["conclusion"]
    print(f"\n== 结论 ==\n  {conclusion}")


def write_report(
    report: dict[str, Any], row_diffs: list[dict[str, Any]],
    output_dir: Path, start_date: str, end_date: str,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    stem = f"crossval_kpl_substitute_{start_date}_{end_date}_{stamp}"
    json_path = output_dir / f"{stem}.json"
    csv_path = output_dir / f"{stem}_diffs.csv"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    if row_diffs:
        pd.DataFrame(row_diffs).to_csv(csv_path, index=False)
    else:
        pd.DataFrame(columns=[
            "trade_date", "ts_code", "diff_class", "orig_board_streak",
            "sub_board_streak", "orig_excluded", "sub_excluded",
            "orig_reasons", "sub_reasons", "orig_theme_leader",
            "sub_theme_leader", "orig_diffusion", "sub_diffusion",
            "orig_is_sel_f4", "sub_is_sel_f4", "orig_one_word",
            "sub_one_word", "orig_layer", "sub_layer",
        ]).to_csv(csv_path, index=False)
    return json_path, csv_path


# ---------------------------------------------------------------------------
# 主流程（只读）
# ---------------------------------------------------------------------------

def run_window(
    conn: Any, start_date: str, end_date: str, lines: tuple[str, ...],
    min_consistency: float, max_examples_per_class: int,
    ntm_gap_max: int | None = None,
    concept_has_u_dp: bool = False,
    ntm_protect_streak: bool = False,
    ntm_mode: str = "comb",
    theme_sub: bool = False,
) -> dict[str, Any]:
    trade_days = [
        str(day) for day in conn.execute(text(
            "SELECT DISTINCT trade_date FROM daily_price "
            "WHERE trade_date <= :end ORDER BY trade_date"
        ), {"end": end_date}).scalars().all()
    ]
    if start_date not in trade_days:
        raise RuntimeError(f"{start_date} 不是 daily_price 中的交易日")
    days = [d for d in trade_days if d >= start_date]
    basic_info = load_stock_basic(conn)
    sh_index = load_sh_index(conn, trade_days)
    sh_map = {
        str(row.trade_date): to_float(row.pct_chg)
        for row in sh_index.itertuples(index=False)
    }
    day_index = {day: i for i, day in enumerate(trade_days)}

    row_diffs: list[dict[str, Any]] = []
    kpl_only_rows = 0
    streak_window = 13
    day_signal_results: list[dict[str, Any]] = []
    day_level_diffs: list[dict[str, Any]] = []
    diff_counts: dict[str, int] = {}
    examples: dict[str, list[dict[str, Any]]] = {}
    demo_days: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    parity_days = 0
    kpl_missing_days = 0
    union_rows = 0
    agree_rows = 0

    concept_cache: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}

    for idx, trade_date in enumerate(days):
        pos = day_index[trade_date]
        if pos == 0:
            skipped.append({"trade_date": trade_date, "reason": "no_prev_day"})
            continue
        prev_date = trade_days[pos - 1]
        for stale in [d for d in concept_cache
                      if d not in (trade_date, prev_date)]:
            del concept_cache[stale]
        days21 = trade_days[max(0, pos - 20):pos + 1]
        cum20 = sh_cum20_single(sh_map, days21)
        market_state_value = market_state(cum20, S2_CONTRACT)
        sh_index_pct = sh_map.get(trade_date)

        day_prices = load_day_prices(conn, trade_date)
        if day_prices.empty:
            skipped.append({"trade_date": trade_date, "reason": "no_day_prices"})
            continue

        if trade_date in concept_cache:
            concept_frame, orig_event_frame = concept_cache[trade_date]
        else:
            concept_frame, orig_event_frame = load_concept_sources(conn, trade_date)
            concept_cache[trade_date] = (concept_frame, orig_event_frame)
        if prev_date in concept_cache:
            concept_frame_prev, orig_event_frame_prev = concept_cache[prev_date]
        else:
            concept_frame_prev, orig_event_frame_prev = (
                load_concept_sources(conn, prev_date))
            concept_cache[prev_date] = (concept_frame_prev, orig_event_frame_prev)

        dp_lt_map = {
            str(code): _pos_int(limit_times)
            for code, limit_times in zip(
                day_prices["ts_code"], day_prices["limit_times"])
        }
        source = load_event_sources(conn, prev_date, trade_date)
        orig_events = event_rows_to_normalized(source)
        u_codes = [
            str(code) for code in
            source.loc[source["ll_limit"].eq("U"), "ts_code"]
        ]
        window_days = trade_days[max(0, pos - streak_window + 1):pos + 1]
        map_codes = sorted(set(u_codes) | set(dp_is_limit_codes(day_prices)))
        trailing_map = load_trailing_limit_counts(
            conn, trade_date, map_codes, window_days)
        gap_map = load_last_gap(conn, trade_date, map_codes, window_days)
        pattern_map = load_limit_pattern(
            conn, trade_date, map_codes, window_days)
        sub_source = build_substitute_event_source(
            source, dp_lt_map, trailing_map, gap_map, ntm_gap_max,
            ntm_protect_streak, ntm_mode, pattern_map,
            set(dp_is_limit_codes(day_prices)))
        sub_events = apply_kpl_absent_overrides(
            event_rows_to_normalized(sub_source))

        day_orig = orig_events[orig_events["trade_date"] == trade_date].copy()
        prev_orig = orig_events[orig_events["trade_date"] == prev_date].copy()
        day_sub = sub_events[sub_events["trade_date"] == trade_date].copy()
        prev_sub = sub_events[sub_events["trade_date"] == prev_date].copy()

        if concept_has_u_dp:
            prev_day_prices = load_day_prices(conn, prev_date)
            prev_u_codes = [
                str(code) for code in
                source.loc[
                    (source["trade_date"] == prev_date)
                    & source["ll_limit"].eq("U"), "ts_code"
                ]
            ]
            prev_window_days = trade_days[max(0, pos - streak_window):pos]
            prev_map_codes = sorted(
                set(prev_u_codes) | set(dp_is_limit_codes(prev_day_prices)))
            prev_dp_lt_map = {
                str(code): _pos_int(limit_times)
                for code, limit_times in zip(
                    prev_day_prices["ts_code"], prev_day_prices["limit_times"])
            }
            prev_trailing_map = load_trailing_limit_counts(
                conn, prev_date, prev_map_codes, prev_window_days)
            prev_gap_map = load_last_gap(
                conn, prev_date, prev_map_codes, prev_window_days)
            prev_pattern_map = load_limit_pattern(
                conn, prev_date, prev_map_codes, prev_window_days)
        else:
            prev_pattern_map = {}
            prev_day_prices = pd.DataFrame()
            prev_dp_lt_map = {}
            prev_trailing_map = {}
            prev_gap_map = {}
        sub_event_frame = substitute_event_frame(
            sub_source,
            day_prices=day_prices if concept_has_u_dp else None,
            dp_limit_times_map=dp_lt_map if concept_has_u_dp else None,
            trailing_count_map=trailing_map if concept_has_u_dp else None,
            last_gap_map=gap_map if concept_has_u_dp else None,
            ntm_gap_max=ntm_gap_max,
            ntm_protect_streak=ntm_protect_streak,
            ntm_mode=ntm_mode,
            pattern_map=pattern_map if concept_has_u_dp else None,
            fill_has_u_from_dp=concept_has_u_dp,
            trade_date=trade_date,
        )
        prev_sub_event_frame = substitute_event_frame(
            sub_source[sub_source["trade_date"] == prev_date],
            day_prices=prev_day_prices if concept_has_u_dp else None,
            dp_limit_times_map=prev_dp_lt_map if concept_has_u_dp else None,
            trailing_count_map=prev_trailing_map if concept_has_u_dp else None,
            last_gap_map=prev_gap_map if concept_has_u_dp else None,
            ntm_gap_max=ntm_gap_max,
            ntm_protect_streak=ntm_protect_streak,
            ntm_mode=ntm_mode,
            pattern_map=prev_pattern_map if concept_has_u_dp else None,
            fill_has_u_from_dp=concept_has_u_dp,
            trade_date=prev_date,
        )

        if day_orig.empty and day_sub.empty:
            skipped.append({"trade_date": trade_date, "reason": "no_events"})
            continue

        kpl_rows = int(conn.execute(text(
            "SELECT count(*) FROM raw_kpl_list WHERE trade_date = :d"
        ), {"d": trade_date}).scalar_one())

        prev_first_board_codes = set(
            str(code) for code in prev_orig.loc[
                (prev_orig["event_type"] == "U")
                & (pd.to_numeric(prev_orig["ll_limit_times"], errors="coerce") == 1),
                "ts_code",
            ]
        )
        promotion_count = 0
        if prev_first_board_codes:
            prev_df = day_prices[
                day_prices["ts_code"].isin(prev_first_board_codes)
            ]
            promotion_count = int((prev_df["limit_times"] >= 2).sum())

        if kpl_rows > 0:
            # 对拍日：双口径各自装配
            parity_days += 1
            try:
                orig_frame, orig_signals = assemble_side_signals(
                    conn, day_orig, prev_first_board_codes, promotion_count,
                    concept_frame, orig_event_frame,
                    concept_frame_prev, orig_event_frame_prev,
                    day_prices, basic_info, sh_index_pct, market_state_value,
                    lines,
                )
                if theme_sub:
                    # 事件层同一份，仅概念层换为 theme 重建（成员=涨停股）
                    sub_concept_frame = theme_concept_frame(orig_event_frame)
                    sub_frame, sub_signals = assemble_side_signals(
                        conn, day_orig, prev_first_board_codes,
                        promotion_count, sub_concept_frame, orig_event_frame,
                        pd.DataFrame(), pd.DataFrame(),
                        day_prices, basic_info, sh_index_pct,
                        market_state_value, lines,
                    )
                else:
                    sub_frame, sub_signals = assemble_side_signals(
                        conn, day_sub, prev_first_board_codes, promotion_count,
                        concept_frame, sub_event_frame,
                        concept_frame_prev, prev_sub_event_frame,
                        day_prices, basic_info, sh_index_pct, market_state_value,
                        lines,
                    )
            except RuntimeError as exc:
                skipped.append({
                    "trade_date": trade_date, "reason": f"assemble: {exc}",
                })
                continue

            orig_lookup = {
                (str(r.trade_date), str(r.ts_code)): r.to_dict()
                for _, r in day_orig.iterrows()
            }
            sub_lookup = {
                (str(r.trade_date), str(r.ts_code)): r.to_dict()
                for _, r in day_sub.iterrows()
            }
            diffs, n_union, n_kpl_only = compare_day_rows(
                orig_frame, sub_frame, orig_lookup, sub_lookup)
            kpl_only_rows += n_kpl_only
            union_rows += n_union
            agree_rows += n_union - len(diffs)
            row_diffs.extend(diffs)
            for d in diffs:
                cls = d["diff_class"]
                diff_counts[cls] = diff_counts.get(cls, 0) + 1
                if len(examples.setdefault(cls, [])) < max_examples_per_class:
                    examples[cls].append(d)

            day_level = compare_day_level(orig_frame, sub_frame)
            if not day_level["agree"]:
                day_level_diffs.append({
                    "trade_date": trade_date, "diffs": day_level["diffs"],
                })

            day_result: dict[str, Any] = {
                "trade_date": trade_date, "signals": {},
            }
            for line in lines:
                o = orig_signals.get(line, set())
                s = sub_signals.get(line, set())
                day_result["signals"][line] = {
                    "agree": o == s,
                    "union": len(o | s),
                    "agree_count": len(o & s),
                    "orig": sorted(o),
                    "sub": sorted(s),
                }
            day_signal_results.append(day_result)
        elif theme_sub:
            # theme-sub 双口径都需要 raw_kpl_list（事件+theme），缺席直接跳过
            skipped.append({
                "trade_date": trade_date, "reason": "no_kpl",
            })
        else:
            # kpl 缺席日：替代口径演示（原口径缺则停，无对比对象）
            kpl_missing_days += 1
            try:
                sub_frame, sub_signals = assemble_side_signals(
                    conn, day_sub, prev_first_board_codes, promotion_count,
                    concept_frame, sub_event_frame,
                    concept_frame_prev, prev_sub_event_frame,
                    day_prices, basic_info, sh_index_pct, market_state_value,
                    lines,
                )
            except RuntimeError as exc:
                skipped.append({
                    "trade_date": trade_date, "reason": f"assemble(sub): {exc}",
                })
                continue
            demo_days.append({
                "trade_date": trade_date,
                "pool": int(len(sub_frame)),
                "eligible": int((~sub_frame["excluded"]).sum()),
                "max_board_height": int(
                    sub_frame["max_board_height"].iloc[0]),
                "market_state": market_state_value,
                "lines": {
                    line: {"signals": sorted(sub_signals.get(line, set()))}
                    for line in lines
                },
            })

        if (idx + 1) % 50 == 0 or idx + 1 == len(days):
            print(f"  ... {idx + 1}/{len(days)} 日（{trade_date}）"
                  f"对拍={parity_days} 缺kpl={kpl_missing_days} "
                  f"行差异累计={len(row_diffs)}")

    row_rate = (agree_rows / union_rows) if union_rows else None
    signal_level = summarize_signals(day_signal_results, lines, min_consistency)
    primary = [ln for ln in ("a1", "m6") if ln in lines]
    gates = [signal_level[ln]["gate_pass"] for ln in primary
             if signal_level[ln]["days_compared"] > 0]
    if theme_sub:
        conclusion = "主题重建口径可用" if (
            row_rate is not None and row_rate >= min_consistency
            and gates and all(gates)
        ) else "主题重建口径暂不可用（见差异类与示例）"
    else:
        conclusion = "替代口径可用" if (
            row_rate is not None and row_rate >= min_consistency
            and gates and all(gates)
        ) else "替代口径暂不可用（见差异类与示例）"

    return (
        {
        "tool": ("crossval_kpl_theme_substitute" if theme_sub
                 else "crossval_kpl_substitute"),
        "window": {"start_date": start_date, "end_date": end_date},
        "caliber": (
            "sub=概念层用kpl_list.theme重建（theme多值拆分、成员=tag=涨停、"
            "hot_num=0）; orig=完整口径raw_kpl_concept_cons；事件层两侧完全相同"
            if theme_sub else
            "substitute=T晚仅limit_list_d+daily_price+kpl_concept_cons+"
            "index_daily+stock_basic+stock_moneyflow（kpl缺席设计内）; "
            "orig=完整口径含raw_kpl_list"
        ),
        "coverage": {
            "trading_days": len(days),
            "parity_days": parity_days,
            "kpl_missing_days": kpl_missing_days,
            "skipped_days": len(skipped),
            "skipped": skipped,
        },
        "row_level": {
            "union_rows": union_rows,
            "agree_rows": agree_rows,
            "agree_rate": round(row_rate, 6) if row_rate is not None else None,
            "diff_counts": diff_counts,
            "kpl_only_rows": kpl_only_rows,
            "examples": examples,
        },
        "signal_level": signal_level,
        "day_level_diffs": day_level_diffs,
        "signal_diff_days": [
            {
                "trade_date": r["trade_date"],
                "lines": {
                    line: {
                        "orig": v["orig"], "sub": v["sub"],
                    } for line, v in r["signals"].items() if not v["agree"]
                },
            } for r in day_signal_results
            if any(not v["agree"] for v in r["signals"].values())
        ],
        "demo_days": demo_days,
        "min_consistency": min_consistency,
        "conclusion": conclusion,
        },
        row_diffs,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="对拍验证：kpl_list 缺席替代口径 vs 完整口径（只读 0 写库）"
    )
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20250116",
                        help="对拍窗口起点 YYYYMMDD（默认 20250116，S2 研究基期）")
    parser.add_argument("--end-date", help="对拍窗口终点 YYYYMMDD（默认最新交易日）")
    parser.add_argument("--lines", default=",".join(LINES),
                        help=f"参与对拍的线（逗号分隔；默认全部：{','.join(LINES)}）")
    parser.add_argument("--min-signal-consistency", type=float,
                        default=DEFAULT_MIN_CONSISTENCY,
                        help="信号级一致率门禁（默认 0.95）")
    parser.add_argument("--max-examples-per-class", type=int, default=10)
    parser.add_argument("--ntm-gap-max", type=int, default=None,
                        help="N天M板 组合规则：排除 ⇔ 近13日涨停次数>连板数 且"
                             " 最近一次非当日涨停距今<=N 交易日（None=沿用"
                             "近13日次数排除）")
    parser.add_argument("--ntm-protect-streak", action="store_true",
                        help="组合规则下保护真连板：连板数>=2（今日为连续涨停"
                             "延续）跳过 N天M板 排除（覆盖 2连板但近13日多次"
                             "涨停 的误排）")
    parser.add_argument("--ntm-mode", default="comb",
                        choices=("comb", "run-window"),
                        help="N天M板 判定模式：comb=组合规则（次数+gap，默认）；"
                             "run-window=形态窗口规则（s==1 仅 B.B 排除，"
                             "s>=2 仅连板前2日内有板排除，由形态串实证）")
    parser.add_argument("--concept-has-u-dp", action="store_true",
                        help="概念层 has_u 用日线 is_limit 全市场补齐"
                             "（kpl-only 股票影响题材扩散/领涨/热度）")
    parser.add_argument("--theme-sub", action="store_true",
                        help="对拍对象改为「题材重建 vs 完整口径」（候选级："
                             "sub 侧仅概念层换 kpl_list.theme 重建，事件层"
                             "两侧相同；仅 a1/a2/a3/a4/b1/m6，不含 bc1）")
    parser.add_argument("--output-dir", type=Path,
                        default=PROJECT_ROOT / "reports")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)
    lines = tuple(ln.strip() for ln in args.lines.split(",") if ln.strip())
    unknown = [ln for ln in lines if ln not in LINES]
    if unknown:
        raise RuntimeError(f"未知线: {unknown}")
    if args.theme_sub and "bc1" in lines:
        raise RuntimeError(
            "--theme-sub 暂不支持 bc1（题材热度增量依赖概念热度，theme 重建"
            "无 hot_num 源）"
        )

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        actual_database, database_user = require_read_only(conn)
        if actual_database != database_name:
            raise RuntimeError("实际数据库与信号工具目标不一致")
        end_date = args.end_date or latest_trading_day(conn)
        start_ts = time.time()
        report, row_diffs = run_window(
            conn, args.start_date, end_date, lines,
            args.min_signal_consistency, args.max_examples_per_class,
            args.ntm_gap_max, args.concept_has_u_dp,
            args.ntm_protect_streak, args.ntm_mode,
            theme_sub=args.theme_sub,
        )
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")
        ).scalar_one())
        transaction.rollback()

    if read_only != "on":
        raise RuntimeError("对拍工具必须运行在只读事务中")
    json_path, csv_path = write_report(
        report, row_diffs, args.output_dir, args.start_date, end_date,
    )
    render_console(report, args.min_signal_consistency)
    print(f"\n报告：{json_path}")
    print(f"差异明细：{csv_path}")
    print(f"耗时：{time.time() - start_ts:.0f}s / "
          f"数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
