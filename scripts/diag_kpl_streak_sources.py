"""秒级诊断：kpl status 连板数 vs 三个替代来源的一致率（只读）。

回答"替代口径连板数该用哪个字段"：
  候选 A：raw_limit_list_d.limit_times（ll_limit_times，Tushare 原始连续涨停天数）
  候选 B：ll_up_stat 'N/M'(N==M)（冻结回退语义）
  候选 C：daily_price.limit_times（日更管线按 close>=up_limit-0.01 重算，含今日）
基准 = board_streak_from_event(kpl_statuses_json，回退 ll_up_stat)（完整口径）。

用法：venv/bin/python scripts/diag_kpl_streak_sources.py --database stock_db \
      [--start-date 20250203 --end-date 20250207]
输出：各候选的逐行一致率 + 分歧示例 + orig 解析为 None 的行（kpl status 缺失/
不可解析形态分布）——用于解释对拍结果中的 sub 新增行。
数据库写入：0 行；只读事务。
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from board_ladder_v2 import board_streak_from_event  # noqa: E402
from crossval_kpl_substitute import (  # noqa: E402
    _recent_boards_for,
    ntm_run_window_exclude,
    substitute_board_streak,
)
from limit_list_d_publication import (  # noqa: E402
    engine_for_database,
    require_read_only,
    validate_database_name,
)
from m6_daily_signal import (  # noqa: E402
    event_rows_to_normalized,
    load_day_prices,
    load_event_sources,
    load_sh_index,
)
from sqlalchemy import text  # noqa: E402

UP_STAT_RE = re.compile(r"^(\d+)/(\d+)$")


def parse_up_stat(value: Any) -> int | None:
    if value is None:
        return None
    match = UP_STAT_RE.match(str(value).strip())
    if match and int(match.group(1)) == int(match.group(2)):
        return int(match.group(1))
    return None


def safe_pos_int(value: Any) -> int | None:
    """空串/None/非法 → None；否则 ≥1 的整数。"""
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number >= 1 and float(number).is_integer():
        return int(number)
    return None



def load_trailing_counts(
    conn: Any, trade_date: str, codes: list[str],
    window_days: list[str],
) -> dict[str, int]:
    """近 window 个交易日内每只股票涨停次数（close >= up_limit - 0.01）。"""
    if not codes or not window_days:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, close, up_limit FROM daily_price "
        "WHERE trade_date = ANY(:days) AND ts_code = ANY(:codes)"
    ), {"days": window_days, "codes": codes}).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        if row.up_limit is None or row.close is None:
            continue
        if float(row.close) >= float(row.up_limit) - 0.01:
            code = str(row.ts_code)
            counts[code] = counts.get(code, 0) + 1
    return counts


def load_last_gap(
    conn: Any, trade_date: str, codes: list[str],
    window_days: list[str],
) -> dict[str, int]:
    """最近一次非当日涨停距今的交易日数（仅当日之前）；无 → 该股票不在 dict。"""
    if not codes or not window_days:
        return {}
    rows = conn.execute(text(
        "SELECT ts_code, trade_date, close, up_limit FROM daily_price "
        "WHERE trade_date = ANY(:days) AND ts_code = ANY(:codes) "
        "AND trade_date < :today"
    ), {"days": window_days, "codes": codes, "today": trade_date}).fetchall()
    index = {d: i for i, d in enumerate(window_days)}
    out: dict[str, int] = {}
    for row in rows:
        if row.up_limit is None or row.close is None:
            continue
        if float(row.close) >= float(row.up_limit) - 0.01:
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


def main() -> None:
    parser = argparse.ArgumentParser(description="kpl status vs 替代连板来源诊断（只读）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--start-date", default="20260801")
    parser.add_argument("--end-date", help="默认=最新交易日")
    parser.add_argument("--ntm-gap-max", type=int, default=None,
                        help="N天M板 组合规则 gap 上限（与 crossval 同参）")
    parser.add_argument("--ntm-protect-streak", action="store_true",
                        help="保护真连板（连板数>=2 跳过 N天M板 排除）")
    parser.add_argument("--ntm-mode", default="comb",
                        choices=("comb", "run-window"),
                        help="N天M板 排除模式（默认 comb；run-window=形态串规则）")
    args = parser.parse_args()
    database_name = validate_database_name(args.database)

    engine = engine_for_database(database_name)
    with engine.connect() as conn:
        transaction = conn.begin()
        require_read_only(conn)
        end_date = args.end_date
        if end_date is None:
            end_date = str(conn.execute(
                text("SELECT max(trade_date) FROM daily_price")).scalar_one())
        all_days = [str(d) for d in conn.execute(text(
            "SELECT DISTINCT trade_date FROM daily_price "
            "WHERE trade_date <= :e ORDER BY trade_date"
        ), {"e": end_date}).scalars().all()]
        trade_days = [d for d in all_days if d >= args.start_date]
        if not trade_days:
            raise RuntimeError(f"{args.start_date}..{end_date} 无交易日")
        if len(all_days) < len(trade_days) + 12:
            raise RuntimeError("窗口起点前不足 12 个交易日，无法计算近 13 日涨停次数；"
                               "请把 --start-date 往后挪")
        day_index = {d: i for i, d in enumerate(all_days)}
        prev_day = str(conn.execute(text(
            "SELECT max(trade_date) FROM daily_price WHERE trade_date < :s"
        ), {"s": trade_days[0]}).scalar_one())

        rows: list[dict[str, Any]] = []
        unparsed: list[dict[str, Any]] = []
        for t in trade_days:
            source = load_event_sources(conn, prev_day, t)
            events = event_rows_to_normalized(source)
            day = events[events["trade_date"] == t]
            day = day[day["event_type"] == "U"]
            dp = load_day_prices(conn, t).set_index("ts_code")
            pos = day_index[t]
            window_days = all_days[max(0, pos - 12):pos + 1]
            u_codes = [str(c) for c in day["ts_code"]]
            trailing = load_trailing_counts(conn, t, u_codes, window_days)
            gap_map = load_last_gap(conn, t, u_codes, window_days)
            pattern_map = load_limit_pattern(conn, t, u_codes, window_days)
            for _, ev in day.iterrows():
                code = str(ev["ts_code"])
                orig = board_streak_from_event(ev)
                ll_lt = safe_pos_int(ev["ll_limit_times"])
                ll_us = parse_up_stat(ev["ll_up_stat"])
                dp_lt = None
                dp_is_limit = False
                if code in dp.index:
                    dp_lt = safe_pos_int(dp.loc[code, "limit_times"])
                    close = dp.loc[code, "close"]
                    up_limit = dp.loc[code, "up_limit"]
                    dp_is_limit = bool(
                        close is not None and up_limit is not None
                        and float(close) >= float(up_limit) - 0.01)
                sub_streak = substitute_board_streak(
                    ev["ll_limit_times"], ev["ll_up_stat"],
                    dp_lt, trailing.get(code), gap_map.get(code),
                    args.ntm_gap_max, args.ntm_protect_streak,
                    ntm_mode=args.ntm_mode,
                    recent_boards=_recent_boards_for(
                        pattern_map.get(code), dp_lt))
                row = {
                    "trade_date": t, "ts_code": code,
                    "orig_streak": orig,
                    "substitute_streak": sub_streak,
                    "kpl_statuses": ev["kpl_statuses_json"],
                    "ll_up_stat": ll_us,
                    "ll_up_stat_raw": ev["ll_up_stat"],
                    "ll_limit_times": ll_lt,
                    "dp_limit_times": dp_lt,
                    "trailing_count": trailing.get(code),
                    "last_gap": gap_map.get(code),
                    "pattern": pattern_map.get(code),
                    "ll_u": str(ev.get("ll_limit")) == "U",
                    "dp_is_limit": dp_is_limit,
                }
                if orig is None:
                    unparsed.append(row)
                else:
                    rows.append(row)
            prev_day = t

        frame = pd.DataFrame(rows)
        print(f"交易日 {len(trade_days)} / U 事件 n={len(frame)} / "
              f"orig 解析 None（不入池）n={len(unparsed)}")

        sub_valid = frame[frame["substitute_streak"].notna()]
        sub_none = frame[frame["substitute_streak"].isna()]
        sub_agree = int((sub_valid["orig_streak"] == sub_valid["substitute_streak"]).sum())
        print(f"== 忠实替代连板数 vs kpl status（含 None==None 全口径一致率）==")
        print(f"  orig 可解析行一致 {sub_agree}/{len(sub_valid)} "
              f"({sub_agree / len(sub_valid):.2%})  "
              f"orig=None & sub=None（N天M板 复现）{len(sub_none)}/{len(unparsed)}")
        sub_bad = sub_valid[sub_valid["orig_streak"] != sub_valid["substitute_streak"]]
        for _, r in sub_bad.head(8).iterrows():
            print(f"    分歧 {r['trade_date']} {r['ts_code']} "
                  f"kpl={r['orig_streak']}({r['kpl_statuses']}) "
                  f"sub={r['substitute_streak']} dp={r['dp_limit_times']} "
                  f"trailing={r['trailing_count']}")

        def dump_boundary(title: str, rows: list[dict[str, Any]]) -> None:
            if not rows:
                print(f"  {title}: 0 行")
                return
            print(f"  {title}（{len(rows)} 行，前 {min(25, len(rows))}）：")
            for r in rows[:25]:
                print(
                    f"    {r['trade_date']} {r['ts_code']} "
                    f"kpl={r['orig_streak']}({r['kpl_statuses']}) "
                    f"sub={r['substitute_streak']} dp={r['dp_limit_times']} "
                    f"ll_lt={r['ll_limit_times']} us={r['ll_up_stat_raw']} "
                    f"trail={r['trailing_count']} gap={r['last_gap']} "
                    f"pat={r['pattern']}"
                )

        print("\n== N天M板 边界（当前规则："
              + (f"gap<={args.ntm_gap_max}"
                 if args.ntm_gap_max is not None else "13日count>S")
              + (" + protect-streak" if args.ntm_protect_streak else "")
              + "）==")
        if len(frame):
            over_excluded = [
                r.to_dict() for _, r in frame.iterrows()
                if pd.isna(r["substitute_streak"])
            ]
            dump_boundary("orig 可解析但 sub 排除（误排：会从替代池消失）",
                          over_excluded)
            high_trail_kept = [
                r.to_dict() for _, r in frame.iterrows()
                if pd.notna(r["orig_streak"])
                and pd.notna(r["substitute_streak"])
                and (r["trailing_count"] or 0) > int(r["orig_streak"])
            ]
            dump_boundary(
                "orig 可解析且 sub 保留（高次数仍保住：真连板对照）",
                high_trail_kept)

        # ---- run-window 规则对 kpl 二分的混淆评估（形态串实证，不连库）----
        all_u_rows = (
            [r.to_dict() for _, r in frame.iterrows()] if len(frame) else []
        ) + unparsed
        if all_u_rows:
            print("\n== run-window 规则（候选）对 kpl 二分混淆 ==")
            evals: list[dict[str, Any]] = []
            for r in all_u_rows:
                s_val = safe_pos_int(r.get("dp_limit_times"))
                if s_val is None:
                    s_val = safe_pos_int(r.get("ll_limit_times"))
                if s_val is None:
                    s_val = parse_up_stat(r.get("ll_up_stat_raw"))
                target = 0 if r.get("orig_streak") is None else 1
                if s_val is None:
                    pred, recent = 0, None
                else:
                    pat = r.get("pattern")
                    recent = None
                    if pat:
                        recent = int(pat[-min(len(pat), s_val + 3):].count("B"))
                    pred = 0 if ntm_run_window_exclude(
                        s_val, r.get("last_gap"), recent,
                        r.get("trailing_count")) else 1
                evals.append({**r, "s": s_val, "recent": recent,
                              "pred": pred, "target": target})
            agree = sum(1 for e in evals if e["pred"] == e["target"])
            fp = [e for e in evals if e["pred"] == 1 and e["target"] == 0]
            fn = [e for e in evals if e["pred"] == 0 and e["target"] == 1]
            print(f"  一致 {agree}/{len(evals)} ({agree / len(evals):.2%}) "
                  f"漏排={len(fp)} 误排={len(fn)}")
            if fp:
                print(f"  -- 漏排（规则保留但 kpl 排除，前 {min(12, len(fp))}）--")
                for e in fp[:12]:
                    print(f"    {e['trade_date']} {e['ts_code']} "
                          f"s={e['s']} kpl={e['orig_streak']}"
                          f"({e['kpl_statuses']}) gap={e['last_gap']} "
                          f"recent={e['recent']} pat={e['pattern']}")
            if fn:
                print(f"  -- 误排（规则排除但 kpl 保留，前 {min(12, len(fn))}）--")
                for e in fn[:12]:
                    print(f"    {e['trade_date']} {e['ts_code']} "
                          f"s={e['s']} kpl={e['orig_streak']}"
                          f"({e['kpl_statuses']}) gap={e['last_gap']} "
                          f"recent={e['recent']} pat={e['pattern']}")
            if evals:
                eval_frame = pd.DataFrame(evals)
                dump_path = PROJECT_ROOT / "reports" / (
                    f"kpl_runwindow_eval_{args.start_date}_{end_date}.csv")
                dump_path.parent.mkdir(parents=True, exist_ok=True)
                eval_frame.to_csv(dump_path, index=False)
                print(f"  评估表（全量 U 行，含 s/gap/recent/trail/pattern/"
                      f"pred/target）：{dump_path}")
        if unparsed:
            under_excluded = [
                r for r in unparsed
                if r["substitute_streak"] is not None
            ]
            dump_boundary("orig 不可解析(N天M板)但 sub 保留（漏排：会混入替代池）",
                          under_excluded)
        unparsed_frame = pd.DataFrame(unparsed) if unparsed else pd.DataFrame()
        if len(unparsed_frame):
            still = unparsed_frame[unparsed_frame["substitute_streak"].notna()]
            print(f"  orig=None 但 sub 仍解析（未复现排除）n={len(still)}")
            for _, r in still.head(8).iterrows():
                print(f"    漏排 {r['trade_date']} {r['ts_code']} "
                      f"kpl={r['kpl_statuses']} sub={r['substitute_streak']} "
                      f"dp={r['dp_limit_times']} trailing={r['trailing_count']}")

        all_rows = pd.concat(
            [frame, unparsed_frame], ignore_index=True
        ) if len(unparsed_frame) else frame
        if len(all_rows):
            print(f"\n== N天M板 规则搜索（目标=kpl 二分：可解析保留 / 不可解析排除）==")
            target = all_rows["orig_streak"].notna().astype(int).to_numpy()
            S = all_rows["orig_streak"].fillna(0).astype(int).to_numpy()
            cur = ((all_rows["trailing_count"].fillna(0).astype(int) <= S)
                   ).astype(int).to_numpy()
            acc = float((cur == target).mean())
            fp = int(((cur == 0) & (target == 1)).sum())
            fn = int(((cur == 1) & (target == 0)).sum())
            print(f"  现规则(13日count>S排除): 一致率={acc:.2%} 过度排除={fp} 漏排={fn}")
            best = (acc, "现规则", fp, fn)
            trailing_arr = all_rows["trailing_count"].fillna(0).astype(int).to_numpy()
            for gap_max in range(1, 13):
                pred = ((all_rows["last_gap"].isna())
                        | (all_rows["last_gap"] > gap_max)).astype(int).to_numpy()
                acc = float((pred == target).mean())
                fp = int(((pred == 0) & (target == 1)).sum())
                fn = int(((pred == 1) & (target == 0)).sum())
                if acc > best[0]:
                    best = (acc, f"gap>{gap_max}", fp, fn)
                if gap_max in (2, 3, 4, 5, 7, 10):
                    print(f"  gap<={gap_max}排除: 一致率={acc:.2%} 过度排除={fp} 漏排={fn}")
                pred_c = ((trailing_arr <= S)
                          | (all_rows["last_gap"].isna())
                          | (all_rows["last_gap"] > gap_max)).astype(int).to_numpy()
                acc_c = float((pred_c == target).mean())
                fp_c = int(((pred_c == 0) & (target == 1)).sum())
                fn_c = int(((pred_c == 1) & (target == 0)).sum())
                if acc_c > best[0]:
                    best = (acc_c, f"组合(count>S且gap<={gap_max})", fp_c, fn_c)
                if gap_max in (2, 3, 4, 5, 7, 10):
                    print(f"  组合(count>S且gap<={gap_max})排除: "
                          f"一致率={acc_c:.2%} 过度排除={fp_c} 漏排={fn_c}")
            print(f"  → 最优: {best}")
            print("\n== has_u 三源覆盖（U 事件行内）==")
            print("  kpl U(涨停/自然涨停):", int(len(all_rows)))
            print("  ll U(limit_list_d.U):", int(all_rows["ll_u"].sum()))
            print("  dp is_limit(daily_price):", int(all_rows["dp_is_limit"].sum()))
            print("  kpl 有但 ll 无:", int((~all_rows["ll_u"]).sum()))
            print("  kpl 有但 dp 无:", int((~all_rows["dp_is_limit"]).sum()))
            print("  dp 有但 ll 无:", int(
                (all_rows["dp_is_limit"] & ~all_rows["ll_u"]).sum()))
            print("  ll 有但 dp 无:", int(
                (all_rows["ll_u"] & ~all_rows["dp_is_limit"]).sum()))

        def rate(col: str) -> None:
            valid = frame[frame[col].notna()]
            if len(valid) == 0:
                print(f"  {col:<18} 无可比行")
                return
            agree = int((valid["orig_streak"] == valid[col]).sum())
            print(f"  {col:<18} 一致 {agree}/{len(valid)} "
                  f"({agree / len(valid):.2%})")
            bad = valid[valid["orig_streak"] != valid[col]].head(8)
            for _, r in bad.iterrows():
                print(f"    分歧 {r['trade_date']} {r['ts_code']} "
                      f"kpl={r['orig_streak']}({r['kpl_statuses']}) "
                      f"{col}={r[col]}")

        print("\n== 替代连板来源 vs kpl status 一致率（orig 可解析行）==")
        rate("ll_limit_times")
        rate("ll_up_stat")
        rate("dp_limit_times")

        if unparsed:
            print(f"\n== orig 解析 None 的行（完整口径不入池；替代口径可能入池）==")
            counter: Counter[str] = Counter()
            for r in unparsed:
                key = str(r["kpl_statuses"]) if r["kpl_statuses"] else "<空>"
                counter[key] += 1
            print("  kpl_statuses_json 分布：", dict(counter.most_common(10)))
            print("  ll_limit_times 分布：",
                  dict(Counter(str(r["ll_limit_times"]) for r in unparsed)
                       .most_common(8)))
            for r in unparsed[:10]:
                print(f"    {r['trade_date']} {r['ts_code']} "
                      f"kpl_statuses={r['kpl_statuses']} "
                      f"ll_up_stat={r['ll_up_stat']} "
                      f"ll_limit_times={r['ll_limit_times']} "
                      f"dp_limit_times={r['dp_limit_times']}")
        read_only = str(conn.execute(
            text("SHOW transaction_read_only")).scalar_one())
        transaction.rollback()
    if read_only != "on":
        raise RuntimeError("诊断必须运行在只读事务中")
    print(f"\n数据库写入：0 行 / transaction_read_only={read_only}")


if __name__ == "__main__":
    main()
