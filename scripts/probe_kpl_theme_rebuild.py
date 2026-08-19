#!/usr/bin/env python3
"""probe_kpl_theme_rebuild.py — 用 kpl_list.theme 重建题材扩散的可行性探测（只读 0 写库）。

背景：A线/BC1/M6 的题材因子（theme_diffusion_ge3 / theme_leader）依赖
raw_kpl_concept_cons（题材成分股），该表仅 20241014 起（扩窗硬墙）。
本探测回答：raw_kpl_list 的 theme 字段（20180102 起）能否重建“题材内涨停
成员数≥3”（扩散）与“领涨题材”，从而把题材因子扩到 2024-10 之前。

输出：
  1. 相关表起点（raw_kpl_list / raw_limit_list_d / raw_kpl_concept_cons /
     raw_kpl_concept 是否存在）。
  2. theme 字段按年填充率（tag=涨停；含去重后题材数/日、样例值与分隔符）。
  3. 重叠窗口（默认 20241014..20260728）theme 重建 vs kpl_concept_cons
     逐日一致性：扩散≥3 旗标一致率、当日最大题材涨停成员数差值分布、
     差异示例（前 10 日）。两边事件集均取 kpl tag=涨停（仅对比题材来源差异）。

用法：
  venv/bin/python scripts/probe_kpl_theme_rebuild.py --database stock_db \
    [--overlap-start 20241014] [--overlap-end 20260728] \
    [--output reports/probe_kpl_theme_rebuild_<ts>.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

THEME_SEPARATORS = ("；", ";", "，", ",", "、", "/", " ", "|")
RAW_TABLES = ["raw_kpl_list", "raw_limit_list_d", "raw_kpl_concept_cons",
              "raw_kpl_concept", "raw_kpl_concept_member", "raw_stk_auction"]


# ---------------------------------------------------------------------------
# 纯函数（可离线测试）
# ---------------------------------------------------------------------------

def split_themes(theme_str: Any) -> list[str]:
    """拆分题材字段为去重后的题材名列表（容忍多种分隔符）。"""
    if theme_str is None:
        return []
    text = str(theme_str).strip()
    if not text or text.lower() in ("nan", "none"):
        return []
    parts = [text]
    for sep in THEME_SEPARATORS:
        nxt: list[str] = []
        for part in parts:
            nxt.extend(part.split(sep))
        parts = nxt
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if p and p not in out:
            out.append(p)
    return out


def day_theme_top_counts(rows: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """按日：题材 → 涨停家数 → top 家数与扩散≥3 旗标。

    rows 需含 trade_date / ts_code / theme 三列；theme 多值按拆分后各算一家。
    """
    out: dict[str, dict[str, Any]] = {}
    for d, g in rows.groupby("trade_date"):
        counter: dict[str, int] = {}
        for _, r in g.iterrows():
            for t in split_themes(r["theme"]):
                counter[t] = counter.get(t, 0) + 1
        top = max(counter.values()) if counter else 0
        out[str(d)] = {"top_count": top, "diffusion_ge3": top >= 3,
                       "n_themes": len(counter), "n_stocks": int(len(g))}
    return out


def compare_day_metrics(
    theme_side: dict[str, dict[str, Any]],
    cons_side: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """逐日对比 theme 重建 vs cons 口径：扩散旗标一致率 + top 差分布。"""
    days = sorted(set(theme_side) & set(cons_side))
    if not days:
        return {"n_days": 0, "diffusion_flag_agree": 0,
                "diffusion_flag_agree_rate": 0.0, "top_count_diff_dist": {},
                "examples": []}
    diff_flag = 0
    top_diff: dict[int, int] = {}
    examples: list[dict[str, Any]] = []
    for d in days:
        t, c = theme_side[d], cons_side[d]
        if t["diffusion_ge3"] != c["diffusion_ge3"]:
            diff_flag += 1
            if len(examples) < 10:
                examples.append({
                    "trade_date": d,
                    "theme": {"top_count": t["top_count"],
                              "diffusion_ge3": t["diffusion_ge3"]},
                    "cons": {"top_count": c["top_count"],
                             "diffusion_ge3": c["diffusion_ge3"]},
                })
        delta = t["top_count"] - c["top_count"]
        top_diff[delta] = top_diff.get(delta, 0) + 1
    return {
        "n_days": len(days),
        "diffusion_flag_agree": len(days) - diff_flag,
        "diffusion_flag_agree_rate": round((len(days) - diff_flag) / len(days), 4),
        "top_count_diff_dist": {str(k): v for k, v in sorted(top_diff.items())},
        "examples": examples,
    }


# ---------------------------------------------------------------------------
# DB 读取（只读）
# ---------------------------------------------------------------------------

def _read_only_conn(database: str) -> Any:
    from stk_auction_availability import engine_for_database
    engine = engine_for_database(database)
    conn = engine.connect()
    conn.exec_driver_sql("SET default_transaction_read_only = on")
    return conn


def probe_starts(conn: Any) -> dict[str, dict[str, str | None]]:
    out: dict[str, dict[str, str | None]] = {}
    for table in RAW_TABLES:
        try:
            row = pd.read_sql(
                f"SELECT min(trade_date) AS mn, max(trade_date) AS mx "
                f"FROM {table}", conn).iloc[0]
            out[table] = {"min": str(row["mn"]) if row["mn"] is not None else None,
                          "max": str(row["mx"]) if row["mx"] is not None else None}
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            out[table] = {"min": None, "max": None,
                          "error": str(exc).split(":")[0][:60]}
    return out


def theme_fill_by_year(conn: Any, start_date: str = "20180101") -> dict[str, Any]:
    frame = pd.read_sql(
        "SELECT trade_date, ts_code, theme FROM raw_kpl_list "
        "WHERE tag='涨停' AND trade_date >= %(f)s ORDER BY trade_date",
        conn, params={"f": start_date})
    frame["trade_date"] = pd.to_datetime(
        frame["trade_date"]).dt.strftime("%Y%m%d")
    frame["year"] = frame["trade_date"].str[:4]
    out: dict[str, Any] = {}
    for year, g in frame.groupby("year"):
        filled = g["theme"].notna() & g["theme"].astype(str).str.strip().ne("")
        sample_days = sorted(g["trade_date"].unique())[:3]
        samples: list[dict[str, Any]] = []
        for d in sample_days:
            sub = g[g["trade_date"] == d]
            vals = sub["theme"].astype(str).tolist()[:8]
            n_themes = len(set(
                t for v in sub["theme"].astype(str) for t in split_themes(v)))
            samples.append({"date": d, "rows": int(len(sub)),
                            "filled": int(sub["theme"].notna().sum()),
                            "n_distinct_themes": n_themes, "values": vals})
        out[str(year)] = {
            "rows": int(len(g)),
            "filled_rate": round(float(filled.mean()), 4),
            "days": int(g["trade_date"].nunique()),
            "samples": samples,
        }
    return out


def load_cons_metrics(conn: Any, start_date: str, end_date: str) -> dict[str, dict[str, Any]]:
    """kpl_concept_cons × kpl 涨停事件：每日每概念涨停成员数 → 当日 top。

    SQL join 优先；若返回空但两表窗口内均有数据（疑似日期/代码格式差异），
    pandas 兜底：两表各自日期规范化后内存合并，给出诊断计数。
    """
    diag: dict[str, int] = {}
    # 语义：raw_kpl_concept_cons.ts_code=概念代码 / con_code=成分股代码
    # （见 kpl_concept_research.compute_concept_stock_day：concept_code=ts_code,
    #   stock_code=con_code）。故 join 键 = cons.con_code vs kpl.ts_code。
    q = (
        "SELECT c.trade_date AS trade_date, c.ts_code AS concept_code, "
        "count(DISTINCT c.con_code) AS members "
        "FROM raw_kpl_concept_cons c "
        "JOIN (SELECT DISTINCT trade_date, ts_code FROM raw_kpl_list "
        "      WHERE tag='涨停' AND trade_date BETWEEN %(f)s AND %(t)s) e "
        "  ON c.trade_date = e.trade_date AND c.con_code = e.ts_code "
        "WHERE c.trade_date BETWEEN %(f)s AND %(t)s "
        "GROUP BY c.trade_date, c.ts_code"
    )
    frame = pd.read_sql(q, conn, params={"f": start_date, "t": end_date})
    diag["sql_join_rows"] = int(len(frame))
    if frame.empty:
        raw_cons = pd.read_sql(
            "SELECT trade_date, ts_code, con_code FROM raw_kpl_concept_cons "
            "WHERE trade_date BETWEEN %(f)s AND %(t)s",
            conn, params={"f": start_date, "t": end_date})
        kpl_up = pd.read_sql(
            "SELECT trade_date, ts_code FROM raw_kpl_list "
            "WHERE tag='涨停' AND trade_date BETWEEN %(f)s AND %(t)s",
            conn, params={"f": start_date, "t": end_date})
        diag["raw_cons_rows"] = int(len(raw_cons))
        diag["kpl_up_rows"] = int(len(kpl_up))
        for col in ("trade_date", "ts_code", "con_code"):
            raw_cons[col] = raw_cons[col].astype(str)
            kpl_up[col] = kpl_up[col].astype(str)
        diag["cons_date_sample"] = str(raw_cons["trade_date"].iloc[0]) \
            if len(raw_cons) else ""
        diag["kpl_date_sample"] = str(kpl_up["trade_date"].iloc[0]) \
            if len(kpl_up) else ""
        raw_cons["trade_date"] = pd.to_datetime(
            raw_cons["trade_date"]).dt.strftime("%Y%m%d")
        kpl_up["trade_date"] = pd.to_datetime(
            kpl_up["trade_date"]).dt.strftime("%Y%m%d")
        diag["cons_code_sample"] = (
            raw_cons["con_code"].drop_duplicates().head(10).tolist())
        diag["kpl_code_sample"] = (
            kpl_up["ts_code"].drop_duplicates().head(10).tolist())
        diag["cons_code_ts_format"] = round(float(
            raw_cons["con_code"].str.match(
                r"^\d{6}\.(SH|SZ|BJ)$").mean()), 4)
        diag["cons_code_kp_format"] = round(float(
            raw_cons["con_code"].str.match(r"^\d{6}\.KP$").mean()), 4)
        diag["common_days"] = int(len(
            set(raw_cons["trade_date"]) & set(kpl_up["trade_date"])))
        code_only = raw_cons[["con_code"]].drop_duplicates().merge(
            kpl_up[["ts_code"]].drop_duplicates(),
            left_on="con_code", right_on="ts_code", how="inner")
        diag["code_only_match"] = int(len(code_only))
        merged = raw_cons.merge(
            kpl_up, left_on=["trade_date", "con_code"],
            right_on=["trade_date", "ts_code"], how="inner")
        diag["merged_rows"] = int(len(merged))
        frame = merged.groupby(["trade_date", "ts_code"]).agg(
            members=("con_code", "nunique")).reset_index()
    frame["trade_date"] = pd.to_datetime(
        frame["trade_date"]).dt.strftime("%Y%m%d")
    out: dict[str, dict[str, Any]] = {}
    for d, g in frame.groupby("trade_date"):
        top = int(g["members"].max())
        out[str(d)] = {"top_count": top, "diffusion_ge3": top >= 3,
                       "n_themes": int(len(g))}
    return {"metrics": out, "diag": diag}


def load_theme_metrics(conn: Any, start_date: str, end_date: str) -> dict[str, dict[str, Any]]:
    frame = pd.read_sql(
        "SELECT trade_date, ts_code, theme FROM raw_kpl_list "
        "WHERE tag='涨停' AND trade_date BETWEEN %(f)s AND %(t)s",
        conn, params={"f": start_date, "t": end_date})
    frame["trade_date"] = pd.to_datetime(
        frame["trade_date"]).dt.strftime("%Y%m%d")
    return day_theme_top_counts(frame)


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def print_report(result: dict[str, Any]) -> None:
    print("== 1) 相关表起点 ==")
    for table, rec in result["starts"].items():
        err = rec.get("error", "")
        print(f"  {table:<24} {rec['min'] or '-'} .. {rec['max'] or '-'}"
              + (f"  [{err}]" if err else ""))

    print("\n== 2) kpl_list.theme 按年填充率（tag=涨停）==")
    for year, rec in sorted(result["theme_by_year"].items()):
        print(f"  {year}: 填充率 {rec['filled_rate']*100:6.1f}%  "
              f"行数 {rec['rows']:>6} / 天数 {rec['days']:>4}")
    print("  样例（每年前 3 日，每样 8 行）：")
    for year, rec in sorted(result["theme_by_year"].items()):
        for s in rec["samples"]:
            vals = " | ".join(v[:18] for v in s["values"][:3])
            print(f"    {year} {s['date']}: rows={s['rows']} filled={s['filled']} "
                  f"题材数={s['n_distinct_themes']} 样={vals}")

    print(f"\n== 3) 重叠窗口一致性（{result['overlap'][0]}..{result['overlap'][1]}）==")
    diag = result.get("cons_diag", {})
    if diag:
        print(f"  诊断: SQL join 行数={diag.get('sql_join_rows', '?')}"
              + (f" | cons 行数={diag['raw_cons_rows']} / kpl 涨停行数={diag['kpl_up_rows']}"
                 f" | 合并行数={diag.get('merged_rows', '?')}"
                 f" | cons 日期样={diag.get('cons_date_sample', '')} "
                 f"kpl 日期样={diag.get('kpl_date_sample', '')}" if "raw_cons_rows" in diag else ""))
        if "cons_code_sample" in diag:
            print(f"  诊断: 共日数={diag['common_days']} / 代码单独匹配数={diag['code_only_match']}")
            print(f"  诊断: cons.con_code 证券格式占比={diag['cons_code_ts_format']}"
                  f" / 概念格式占比={diag['cons_code_kp_format']}")
            print(f"  诊断: cons.con_code 样={diag['cons_code_sample']}")
            print(f"  诊断: kpl.ts_code   样={diag['kpl_code_sample']}")
    cmp = result["compare"]
    print(f"  覆盖日 {cmp['n_days']} / 扩散≥3 旗标一致 "
          f"{cmp['diffusion_flag_agree']} 日（一致率 "
          f"{cmp['diffusion_flag_agree_rate']*100:.1f}%）")
    dist = cmp["top_count_diff_dist"]
    print("  当日最大题材涨停家数差（theme−cons）分布: "
          + ", ".join(f"{k}:{v}" for k, v in sorted(dist.items(), key=lambda x: int(x[0]))))
    for ex in cmp["examples"][:10]:
        print(f"    差异 {ex['trade_date']}: theme top={ex['theme']['top_count']} "
              f"(ge3={ex['theme']['diffusion_ge3']}) vs "
              f"cons top={ex['cons']['top_count']} (ge3={ex['cons']['diffusion_ge3']})")
    if cmp["n_days"]:
        rate = cmp["diffusion_flag_agree_rate"]
        verdict = ("可行" if rate >= 0.95 else
                   ("部分可行（需归因差异来源）" if rate >= 0.85 else "暂不可行"))
        print(f"  → 判定：{verdict}（阈值 95% / 85%）")
        result["verdict"] = verdict


def main() -> None:
    parser = argparse.ArgumentParser(
        description="kpl_list.theme 重建题材扩散可行性探测（只读 0 写库）")
    parser.add_argument("--database", default="stock_db")
    parser.add_argument("--overlap-start", default="20241014")
    parser.add_argument("--overlap-end", default="20260728")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    conn = _read_only_conn(args.database)
    try:
        result: dict[str, Any] = {
            "overlap": [args.overlap_start, args.overlap_end],
            "starts": probe_starts(conn),
            "theme_by_year": theme_fill_by_year(conn, "20180101"),
            "compare": {},
        }
        theme_side = load_theme_metrics(conn, args.overlap_start, args.overlap_end)
        cons_result = load_cons_metrics(conn, args.overlap_start, args.overlap_end)
        result["cons_diag"] = cons_result["diag"]
        result["compare"] = compare_day_metrics(theme_side, cons_result["metrics"])
    finally:
        conn.close()

    result["verdict"] = "未判定"
    print_report(result)
    print("\n口径：两边事件集均取 kpl tag=涨停（仅对比题材来源差异）；theme 多值按拆分计；只读 0 写库")

    output = args.output
    if output is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = str(PROJECT_ROOT / "reports" /
                     f"probe_kpl_theme_rebuild_{ts}.json")
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    import os
    os.chmod(output, 0o600)
    print(f"探测 JSON 已写：{output}")


if __name__ == "__main__":
    main()
