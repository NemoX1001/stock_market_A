#!/usr/bin/env python3
"""Independently check the frozen native position function against raw research.

This acceptance step is deliberately limited to the blocked-overlap experiment:
no supplemental factors are read or constructed. The production module is never
imported. Only its frozen load_position_features AST is compiled, with a memory
connection that permits the single original read query and never opens a DB.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from datetime import date, timedelta
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

import pandas as pd
from sqlalchemy import text


ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("price_pct_60", "gain_5d")
READ_SQL = (
    "SELECT ts_code, trade_date, close, adj_factor FROM daily_price "
    "WHERE ts_code = ANY(:codes) AND trade_date <= :date "
    "ORDER BY ts_code, trade_date"
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def inside(root, relative):
    path = (root / relative).resolve()
    require(path.is_relative_to(root.resolve()), "manifest path escapes its root")
    return path


def check_hash(path, expected):
    require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
            "invalid declared SHA256")
    require(sha256(path) == expected, f"frozen checksum mismatch: {path}")


def verify_manifest(root):
    manifest = read_json(root / "checksums.json")
    require(isinstance(manifest, dict) and manifest, "empty checksum manifest")
    for relative, expected in manifest.items():
        check_hash(inside(root, relative), expected)
    return manifest


def key(row):
    code, day = row["ts_code"], row["trade_date"]
    require(isinstance(code, str) and re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code),
            "invalid frozen symbol")
    require(isinstance(day, str) and re.fullmatch(r"\d{8}", day),
            "invalid frozen date")
    date(int(day[:4]), int(day[4:6]), int(day[6:]))
    return code, day


def sql_float(value, field):
    """daily_price close and adj_factor are captured PostgreSQL float8 columns."""
    if value is None:
        return None
    require(not isinstance(value, bool), f"boolean is not a SQL {field} value")
    result = float(value)
    require(math.isfinite(result), f"nonfinite SQL {field} value")
    if field == "adj_factor":
        require(result > 0, "nonpositive SQL adjustment factor")
    return result


class MemoryResult:
    def __init__(self, rows):
        self._rows = tuple(rows)

    def fetchall(self):
        return list(self._rows)


class MemoryConnection:
    """Read-only, date-bounded SQL stand-in; exposes no engine or DB access."""
    def __init__(self, rows):
        self.by_code = defaultdict(list)
        seen = set()
        for row in rows:
            code, day = key(row)
            require((code, day) not in seen, "duplicate frozen history key")
            seen.add((code, day))
            self.by_code[code].append((code, day, sql_float(row["close"], "close"),
                                       sql_float(row["adj_factor"], "adj_factor")))
        for rows_for_code in self.by_code.values():
            rows_for_code.sort(key=lambda row: row[1])
        self.query_count = 0
        self.audit = []

    def execute(self, statement, parameters):
        require(" ".join(str(statement).split()) == READ_SQL,
                "memory connection permits only the frozen position SELECT")
        require(set(parameters) == {"codes", "date"}, "unexpected query parameters")
        codes, day = parameters["codes"], parameters["date"]
        require(isinstance(codes, list) and all(isinstance(c, str) for c in codes),
                "query codes must be a list of strings")
        key({"ts_code": "000001.SH", "trade_date": day})
        result = [row for code in sorted(set(codes))
                  for row in self.by_code.get(code, ()) if row[1] <= day]
        require(all(row[1] <= day for row in result), "future row entered native query")
        self.query_count += 1
        self.audit.append(dict(trade_date=day, requested_codes=len(set(codes)),
                               returned_rows=len(result), future_rows=0))
        return MemoryResult(result)


def load_functions(native_source, pure_source):
    source = native_source.read_text(encoding="utf-8")
    functions = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == "load_position_features"]
    require(len(functions) == 1 and not functions[0].decorator_list,
            "expected one undecorated native position function")
    tree = ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[]))
    native_namespace = {"pd": pd, "Any": Any, "text": text}
    exec(compile(tree, str(native_source), "exec"), native_namespace)
    # This frozen module contains pure computations and standard-library imports.
    # Compile directly to avoid importing live project code or writing pyc files.
    pure_namespace = {"__name__": "frozen_adjustment_position_acceptance"}
    exec(compile(pure_source.read_text(encoding="utf-8"), str(pure_source), "exec"),
         pure_namespace)
    function_hash = hashlib.sha256(ast.dump(functions[0], include_attributes=False).encode()).hexdigest()
    return native_namespace["load_position_features"], pure_namespace["_position"], function_hash


def fixture_self_test(native, position):
    def rows(count=61, flat=False):
        return [dict(ts_code="000001.SZ", trade_date=(date(2026, 1, 1) + timedelta(days=i)).strftime("%Y%m%d"),
                     close="10" if flat else str(i + 1), adj_factor="1") for i in range(count)]

    cases = []
    for name, history in (("numeric_strings", rows()), ("flat", rows(flat=True)),
                          ("short", rows(60))):
        cases.append((name, history))
    missing_old_factor = rows()
    missing_old_factor[5]["adj_factor"] = None
    cases.append(("old_factor_missing_gain_independent", missing_old_factor))
    missing_close = rows()
    missing_close[5]["close"] = None
    cases.append(("null_close_legacy_min_periods", missing_close))
    missing_prev_close = rows()
    missing_prev_close[-2]["close"] = None
    cases.append(("null_previous_close", missing_prev_close))
    completed = []
    for name, history in cases:
        day = history[-1]["trade_date"]
        conn = MemoryConnection(history)
        actual = native(conn, day, ["000001.SZ"]).get("000001.SZ", dict.fromkeys(FIELDS))
        expected = position(history, day, "legacy_fill_one")
        require(actual == expected["values"], f"fixture parity failure: {name}")
        if name == "flat":
            require(actual == {"price_pct_60": None, "gain_5d": 0.0}, "flat result changed")
        if name == "short":
            require(expected["status"] == "insufficient_history", "short fixture rescued")
        if name == "old_factor_missing_gain_independent":
            strict = position(history, day, "strict_raw")["values"]
            require(strict["price_pct_60"] is None and strict["gain_5d"] == actual["gain_5d"],
                    "gain incorrectly depends on all 60 factors")
        completed.append(name)
    base = rows()
    day = base[-1]["trade_date"]
    future = dict(ts_code="000001.SZ", trade_date="20261231", close="99999", adj_factor="99999")
    require(native(MemoryConnection(base), day, ["000001.SZ"]) ==
            native(MemoryConnection([future, *reversed(base)]), day, ["000001.SZ"]),
            "future or row order changed native position")
    completed.append("future_exclusion_and_input_order")
    conn = MemoryConnection(base)
    for statement, parameters in ((text("DELETE FROM daily_price"), {"codes": [], "date": day}),
                                  (text(READ_SQL), {"codes": [], "date": day, "extra": 1})):
        try:
            conn.execute(statement, parameters)
        except ValueError:
            pass
        else:
            raise ValueError("memory connection admitted an unauthorized query")
    completed.append("nonselect_and_extra_parameters_rejected")
    return dict(passed=True, case_count=len(completed), cases=completed)


def verify(experiment):
    frozen, replay = experiment / "frozen", experiment / "replay"
    verify_manifest(frozen)
    plan = read_json(frozen / "plan.json")
    parent = inside(ROOT, plan["parent"])
    check_hash(parent / "checksums.json", plan["parent_manifest_sha256"])
    parent_manifest = read_json(parent / "checksums.json")
    for relative, expected in plan["parent_files"].items():
        require(parent_manifest.get(relative) == expected, "parent manifest declaration mismatch")
        check_hash(inside(parent, relative), expected)
    for relative in ("short_history_observations.json", "capture/schema_stock_db.jsonl.gz"):
        check_hash(parent / relative, parent_manifest[relative])
    # A missing replay summary fails before any acceptance output is created.
    verify_manifest(replay)
    summary = read_json(replay / "summary.json")
    require(summary.get("status") == "blocked_overlap_no_overlay",
            "this acceptance script covers the blocked-overlap raw baseline only")
    gate = read_json(replay / "overlap_gate.json")
    require(gate["status"] == "blocked" and gate["rescaled"] is False,
            "overlap gate did not block without rescaling")
    require(summary["matched"] == gate["matched"] and summary["conflicts"] == len(gate["conflicts"])
            and summary["missing"] == len(gate["missing"])
            and gate["matched"] + len(gate["conflicts"]) + len(gate["missing"]) == gate["anchor_keys"]
            and len(gate["conflicts"]) > 0, "inconsistent blocked overlap evidence")

    native_source = frozen / "execution_code/scripts/m6_daily_signal.py"
    pure_source = frozen / "execution_code/scripts/research_adjustment_overlay.py"
    check_hash(native_source, plan["code_sha256"]["scripts/m6_daily_signal.py"])
    check_hash(pure_source, plan["code_sha256"]["scripts/research_adjustment_overlay.py"])
    native, position, function_hash = load_functions(native_source, pure_source)
    self_test = fixture_self_test(native, position)

    schema = read_jsonl(parent / "capture/schema_stock_db.jsonl.gz")
    for field in ("close", "adj_factor"):
        matches = [row for row in schema if row["table_name"] == "daily_price" and row["column_name"] == field]
        require(len(matches) == 1 and matches[0]["data_type"] == "double precision"
                and matches[0]["udt_name"] == "float8", "SQL float conversion assumption changed")
    history = read_jsonl(parent / "capture/position_history_before.jsonl.gz")
    history += read_jsonl(parent / "capture/position_history_window.jsonl.gz")
    conn = MemoryConnection(history)
    by_code = defaultdict(list)
    for row in history:
        by_code[row["ts_code"]].append(row)
    for rows in by_code.values():
        rows.sort(key=lambda row: row["trade_date"])
    windows = read_json(frozen / "windows.json")
    window_keys = [key(row) for row in windows]
    require(len(window_keys) == len(set(window_keys)) == 2601, "expected all 2601 unique U windows")
    days = sorted({day for _, day in window_keys})
    require(days == plan["signal_days"] and len(days) == 43, "expected the fixed 43 signal days")
    grouped = defaultdict(list)
    for code, day in window_keys:
        grouped[day].append(code)

    records, mismatches = [], []
    available = {mode: Counter() for mode in ("native", "legacy", "strict_original")}
    field_states = {mode: {field: Counter() for field in FIELDS} for mode in ("legacy", "strict_original")}
    low_pos = Counter()
    gain_equal = 0
    observed_short = []
    for day in days:
        native_values = native(conn, day, sorted(grouped[day]))
        require(set(native_values).issubset(grouped[day]), "native returned an unrequested symbol")
        for code in sorted(grouped[day]):
            selected = [row for row in by_code[code] if row["trade_date"] <= day]
            require(selected and selected[-1]["trade_date"] == day, "frozen U window lacks its T row")
            legacy = position(by_code[code], day, "legacy_fill_one")
            strict = position(by_code[code], day, "strict_raw")
            actual = native_values.get(code, dict.fromkeys(FIELDS))
            for field in FIELDS:
                for mode, values in (("native", actual), ("legacy", legacy["values"]),
                                     ("strict_original", strict["values"])):
                    available[mode][field] += values[field] is not None
                for mode, result in (("legacy", legacy), ("strict_original", strict)):
                    field_states[mode][field][result["field_status"][field]] += 1
                if actual[field] != legacy["values"][field]:
                    mismatches.append(dict(ts_code=code, trade_date=day, field=field,
                                           native=actual[field], pure_legacy=legacy["values"][field]))
            if legacy["status"] == "insufficient_history":
                require(code not in native_values and actual == dict.fromkeys(FIELDS)
                        and strict["status"] == "insufficient_history", "short window was rescued")
                observed_short.append(dict(code=code, day=day, captured_observed_bars=len(selected)))
            gain_equal += actual["gain_5d"] == strict["values"]["gain_5d"]
            pct = actual["price_pct_60"]
            native_low = pct is not None and pct <= 1 / 3
            pure_pct = legacy["values"]["price_pct_60"]
            pure_low = pure_pct is not None and pure_pct <= 1 / 3
            if native_low != pure_low:
                mismatches.append(dict(ts_code=code, trade_date=day, field="low_pos_weak",
                                       native=native_low, pure_legacy=pure_low))
            low_pos["true" if native_low else "false"] += 1
            low_pos["available" if pct is not None else "unavailable"] += 1
            records.append(dict(ts_code=code, trade_date=day, captured_history_rows_through_T=len(selected),
                                native=actual, legacy=legacy, strict_original=strict,
                                native_low_pos_weak_boolean=native_low,
                                position_value_available=pct is not None))

    expected_short = [dict(code=row["code"], day=row["day"], captured_observed_bars=row["captured_observed_bars"])
                      for row in read_json(parent / "short_history_observations.json")]
    short_order = lambda row: (row["day"], row["code"])
    assertions = dict(
        all_2601_unique_windows_preserved=len(records) == 2601,
        all_43_days_checked=conn.query_count == 43,
        legacy_exact_float_parity=not mismatches,
        short_history_16_keys_and_bar_counts_preserved=(len(observed_short) == 16 and
            sorted(observed_short, key=short_order) == sorted(expected_short, key=short_order)),
        legacy_available_2585_each_field=dict(available["legacy"]) == dict.fromkeys(FIELDS, 2585),
        strict_original_available_price_0_gain_2585=dict(available["strict_original"]) ==
            {"price_pct_60": 0, "gain_5d": 2585},
        strict_original_gain_matches_native_all_2601=gain_equal == 2601,
        legacy_low_pos_true_93_false_2508_available_2585=dict(low_pos) ==
            {"true": 93, "false": 2508, "available": 2585, "unavailable": 16},
        future_rows_returned_zero=all(row["future_rows"] == 0 for row in conn.audit),
    )
    passed = all(assertions.values())
    inputs = {"frozen/checksums.json": sha256(frozen / "checksums.json"),
              "frozen/plan.json": sha256(frozen / "plan.json"),
              "frozen/windows.json": sha256(frozen / "windows.json"),
              "replay/checksums.json": sha256(replay / "checksums.json"),
              "replay/summary.json": sha256(replay / "summary.json"),
              "replay/overlap_gate.json": sha256(replay / "overlap_gate.json"),
              **{f"parent/{relative}": value for relative, value in plan["parent_files"].items()}}
    for relative in ("short_history_observations.json", "capture/schema_stock_db.jsonl.gz"):
        inputs[f"parent/{relative}"] = parent_manifest[relative]
    return dict(status="native_raw_baseline_parity_passed" if passed else "native_raw_baseline_parity_failed",
                passed=passed, source_replay_status=summary["status"],
                verification_scope="frozen raw legacy position observations and strict raw dependency counts only",
                native_source_sha256=sha256(native_source), native_function_ast_sha256=function_hash,
                pure_source_sha256=sha256(pure_source), verifier_sha256=sha256(Path(__file__)),
                python_version=sys.version.split()[0], pandas_version=pd.__version__,
                exact_float_comparison=True, tolerance_used=None,
                sql_numeric_semantics="PostgreSQL float8; numeric strings converted to float; None preserved",
                window_count=len(records), signal_day_count=len(days), signal_days=days,
                native_query_count=conn.query_count, query_audit=conn.audit,
                availability={mode: dict(counts) for mode, counts in available.items()},
                field_status_counts={mode: {field: dict(counts) for field, counts in fields.items()}
                                     for mode, fields in field_states.items()},
                low_pos_weak_legacy=dict(low_pos), short_history_windows=observed_short,
                assertions=assertions, mismatches=mismatches, fixture_self_test=self_test,
                overlap_gate=dict(anchor_keys=gate["anchor_keys"], matched=gate["matched"],
                                  conflicts=len(gate["conflicts"]), missing=len(gate["missing"])),
                input_sha256=inputs, windows=records,
                supplemented_parity_performed=False, supplemental_factors_read=False,
                overlay_generated=False, supplemental_comparison_generated=False,
                database_connections=0, api_requests=0, production_writes=0,
                decision_fields_recomputed=False, full_strategy_decision_invariance_certified=False,
                signals_generated=False, returns_computed=False, returns_invariance_certified=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, default=ROOT / "reports/adjustment_research_20261028")
    parser.add_argument("--output", type=Path, help="new JSON only; defaults to experiment/native_parity.json")
    args = parser.parse_args(argv)
    experiment = args.experiment.resolve()
    output = (args.output or experiment / "native_parity.json").resolve()
    require(output.is_relative_to(experiment), "output must stay inside this research experiment")
    require(output.name == "native_parity.json", "output must be a new native_parity.json")
    require(not output.exists(), "refusing to overwrite an existing native parity artifact")
    result = verify(experiment)
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    # Exclusive creation: never overwrite an artifact even if another run races.
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
    print(json.dumps({key: result[key] for key in ("status", "window_count", "signal_day_count",
                      "native_query_count", "supplemented_parity_performed")}, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
