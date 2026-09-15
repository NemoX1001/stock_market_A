"""Tracked preview trade archives remain complete and isolated from formal records."""
from __future__ import annotations

import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
METADATA_COLUMNS = [
    "origin_signal_file", "origin_preview", "archive_reason", "archived_on",
]
SPECS = {
    "m6": ("signal_date", 20),
    "s26": ("trade_date", 47),
    "s27": ("trade_date", 8),
}


class PreviewTradeHistoryTest(unittest.TestCase):
    def test_archives_are_complete_unique_and_disjoint(self) -> None:
        for line, (date_column, expected_rows) in SPECS.items():
            with self.subTest(line=line):
                formal = pd.read_csv(
                    PROJECT_ROOT / line / "trades.csv",
                    dtype=str, keep_default_na=False,
                )
                archive = pd.read_csv(
                    PROJECT_ROOT / line / "preview_trades_history.csv",
                    dtype=str, keep_default_na=False,
                )
                self.assertEqual(len(archive), expected_rows)
                self.assertEqual(
                    list(archive.columns),
                    [*formal.columns, *METADATA_COLUMNS],
                )
                key_columns = [date_column, "ts_code"]
                self.assertFalse(formal.duplicated(key_columns).any())
                self.assertFalse(archive.duplicated(key_columns).any())
                formal_keys = set(map(tuple, formal[key_columns].to_numpy()))
                archive_keys = set(map(tuple, archive[key_columns].to_numpy()))
                self.assertTrue(formal_keys.isdisjoint(archive_keys))
                self.assertTrue(
                    archive["origin_preview"].str.strip().str.lower()
                    .isin({"1", "true", "yes"}).all()
                )
                self.assertTrue(
                    archive["origin_signal_file"].str.match(
                        r"T_\d{8}\.csv"
                    ).all()
                )
                self.assertTrue(
                    archive["archive_reason"].eq(
                        "preview signal excluded from formal trade records"
                    ).all()
                )
                self.assertTrue(archive["archived_on"].eq("2026-09-15").all())
                self.assertFalse(
                    archive[
                        ["actual_entry_price", "actual_exit_price", "actual_fees"]
                    ].ne("").any(axis=None)
                )


if __name__ == "__main__":
    unittest.main()
