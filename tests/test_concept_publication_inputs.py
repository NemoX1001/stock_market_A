import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from concept_publication_inputs import digest, validated, verify_manifest

DAY = "20260824"
def row(**changes):
    value = dict(ts_code="000001.KP", name="x", con_name="stock",
                 con_code="000001.SZ", trade_date=DAY, desc="", hot_num=1)
    value.update(changes)
    return value
class PublicationInputsTests(unittest.TestCase):
    def test_numeric_representations_have_same_business_hash(self):
        expected = validated([row()], DAY)
        for value in [1, 1.0, "1.000", "01", "1e0"]:
            self.assertEqual(validated([row(hot_num=value)], DAY), expected)
        self.assertEqual(len(digest(next(iter(expected.values())))), 64)
    def test_invalid_popularity_rejected(self):
        for value in [None, "", True, -1, 1.5, "NaN", "Infinity"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validated([row(hot_num=value)], DAY)
    def test_wrong_keys_duplicates_names_and_missing_fields_rejected(self):
        cases = [[row(trade_date="20260825")], [row(ts_code="bad")],
                 [row(), row()], [row(), row(con_code="000002.SZ", name="other")],
                 [row(name=2)]]
        bad = row(); bad.pop("desc"); cases.append([bad])
        for rows in cases:
            with self.assertRaises(ValueError): validated(rows, DAY)
    def test_inputs_not_mutated(self):
        source = [row(hot_num="1.0")]; before = copy.deepcopy(source)
        validated(source, DAY); self.assertEqual(source, before)
    def test_source_manifest_tamper_and_escape_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root/"data").write_text("source")
            checks = {"data": hashlib.sha256(b"source").hexdigest()}
            (root/"checksums.json").write_text(json.dumps(checks))
            verify_manifest(root)
            (root/"data").write_text("changed")
            with self.assertRaises(ValueError): verify_manifest(root)
            (root/"checksums.json").write_text(json.dumps({"../escape": "0"*64}))
            with self.assertRaises(ValueError): verify_manifest(root)
    def test_empty_manifest_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); (root/"checksums.json").write_text("{}")
            with self.assertRaises(ValueError): verify_manifest(root)
if __name__ == "__main__": unittest.main()
