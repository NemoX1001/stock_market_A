"""daily_four_sources 四源发布链离线测试（不连库、不执行真实命令）。

覆盖：四源注册表、链路脚本名映射、四步参数构造（fresh/resume/行数勾稽）、
dry-run 目录命名、计划 JSON 行数读取、按 mtime 的最新产物选取。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")

from daily_four_sources import (  # noqa: E402
    FOUR_SOURCES,
    BACKUP_GLOB,
    DRY_RUN_GLOB,
    PLAN_GLOB,
    backup_args,
    dry_run_args,
    expected_dry_run_dir,
    max_mtime,
    newest_matching_file,
    plan_raw_rows,
    prepare_args,
    publish_args,
    raw_table_name,
    script_name,
)

EXPECTED_SOURCES = {"limit_list_d", "kpl_list", "kpl_concept_cons", "stk_auction"}


class RegistryTest(unittest.TestCase):
    def test_four_sources_complete(self) -> None:
        self.assertEqual(
            {item["source"] for item in FOUR_SOURCES}, EXPECTED_SOURCES)

    def test_raw_table_names(self) -> None:
        for item in FOUR_SOURCES:
            self.assertEqual(
                raw_table_name(item["source"]), f"raw_{item['source']}")

    def test_script_names(self) -> None:
        for source in EXPECTED_SOURCES:
            self.assertEqual(script_name("dry_run", source),
                             f"backfill_{source}_dry_run.py")
            self.assertEqual(script_name("prepare", source),
                             f"prepare_{source}_publication.py")
            self.assertEqual(script_name("backup", source),
                             f"backup_{source}_target.py")
            self.assertEqual(script_name("publish", source),
                             f"publish_{source}.py")

    def test_unknown_kind_rejected(self) -> None:
        with self.assertRaises(ValueError):
            script_name("nope", "kpl_list")


class ArgsBuilderTest(unittest.TestCase):
    def test_dry_run_args_fresh(self) -> None:
        self.assertEqual(dry_run_args("kpl_list", "20260817"),
                         ["20260817", "20260817"])

    def test_dry_run_args_resume(self) -> None:
        self.assertEqual(
            dry_run_args("kpl_list", "20260817",
                         resume_dir=Path("/tmp/run_dir")),
            ["20260817", "20260817", "--resume", "/tmp/run_dir"])

    def test_prepare_args(self) -> None:
        self.assertEqual(
            prepare_args("limit_list_d", Path("/tmp/run"), "stock_db"),
            ["/tmp/run", "--target-database", "stock_db"])

    def test_backup_args(self) -> None:
        self.assertEqual(
            backup_args("stk_auction", Path("/tmp/plan.json")),
            ["/tmp/plan.json"])

    def test_publish_args(self) -> None:
        self.assertEqual(
            publish_args("kpl_concept_cons", Path("/tmp/plan.json"),
                         Path("/tmp/manifest.json"), "stock_db", 775),
            ["/tmp/plan.json", "/tmp/manifest.json", "--apply",
             "--confirm-target", "stock_db", "--confirm-rows", "775"])


class NamingAndSelectionTest(unittest.TestCase):
    def test_expected_dry_run_dir(self) -> None:
        self.assertEqual(
            expected_dry_run_dir(
                PROJECT_ROOT, "kpl_list", "20260817", "c1ad1f467b9c"),
            PROJECT_ROOT / "reports"
            / "kpl_list_backfill_dry_run_20260817_20260817_c1ad1f467b9c")

    def test_glob_templates(self) -> None:
        self.assertEqual(
            PLAN_GLOB.format(source="kpl_list", database="stock_db"),
            "kpl_list_publication_plan_stock_db_*.json")
        self.assertEqual(
            BACKUP_GLOB.format(source="stk_auction", date="20260817", database="stock_db"),
            "before_stk_auction_publish_stock_db_20260817_20260817_*/manifest.json")
        self.assertEqual(
            DRY_RUN_GLOB.format(source="limit_list_d", date="20260817"),
            "limit_list_d_backfill_dry_run_20260817_20260817_*")

    def test_newest_matching_file_picks_newest_after_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            old = directory / "plan_old.json"
            new = directory / "plan_new.json"
            old.write_text("{}", encoding="utf-8")
            time.sleep(0.01)
            threshold = max_mtime(directory, "plan_*.json")
            new.write_text("{}", encoding="utf-8")
            self.assertEqual(
                newest_matching_file(directory, "plan_*.json", threshold),
                new)

    def test_newest_matching_file_filters_below_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "plan.json").write_text("{}", encoding="utf-8")
            threshold = max_mtime(directory, "plan_*.json")
            self.assertIsNone(
                newest_matching_file(directory, "plan_*.json", threshold))

    def test_plan_raw_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan.json"
            plan.write_text(json.dumps({"raw_rows": 7896}), encoding="utf-8")
            self.assertEqual(plan_raw_rows(plan), 7896)


if __name__ == "__main__":
    unittest.main()


class _FakeResult:
    def __init__(self, published: bool) -> None:
        self._published = published

    def scalar_one(self) -> int:
        return 1 if self._published else 0


class _FakeConn:
    def __init__(self, published: bool) -> None:
        self._published = published

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def execute(self, *args: object, **kwargs: object) -> _FakeResult:
        return _FakeResult(self._published)


class _FakeEngine:
    def __init__(self, published: bool) -> None:
        self._published = published

    def connect(self) -> _FakeConn:
        return _FakeConn(self._published)


def _make_runner(root: Path, trade_date: str, fail_at: str | None = None,
                 calls: list[list[str]] | None = None):
    """桩执行器：按脚本名模拟产物，记录调用；可指定某环节抛错。"""
    reports = root / "reports"
    backups = root / "backups"
    reports.mkdir(parents=True, exist_ok=True)
    backups.mkdir(parents=True, exist_ok=True)

    pattern = re.compile(
        r"^(?:backfill|prepare|backup|publish)_(.+?)"
        r"(?:_dry_run|_publication|_target)?\.py$")

    def runner(command: list[str], cwd: Path) -> None:
        if calls is not None:
            calls.append(command)
        name = Path(command[1]).name
        if fail_at is not None and name.startswith(fail_at):
            raise __import__("subprocess").CalledProcessError(1, command)
        match = pattern.match(name)
        source = match.group(1) if match else "unknown"
        if name.startswith("backfill_"):
            args = command[2:]
            if "--resume" in args:
                run_dir = Path(args[args.index("--resume") + 1])
            else:
                run_dir = reports / f"{source}_backfill_dry_run_{trade_date}_{trade_date}_testcommit"
            run_dir.mkdir(parents=True, exist_ok=True)
        elif name.startswith("prepare_"):
            plan = reports / f"{source}_publication_plan_stock_db_fake.json"
            plan.write_text('{"raw_rows": 123}', encoding="utf-8")
        elif name.startswith("backup_"):
            manifest_dir = backups / f"before_{source}_publish_stock_db_{trade_date}_{trade_date}_fake"
            manifest_dir.mkdir(parents=True, exist_ok=True)
            (manifest_dir / "manifest.json").write_text("{}", encoding="utf-8")
        elif name.startswith("publish_"):
            return

    return runner


class RunSourceChainTest(unittest.TestCase):
    def test_skipped_when_already_published(self) -> None:
        from unittest import mock

        from daily_four_sources import run_source_chain
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls: list[list[str]] = []
            spec = {"source": "kpl_list", "raw_table": "raw_kpl_list",
                    "label": "kpl_list"}
            with mock.patch("daily_four_sources.git_commit_short",
                            return_value="testcommit"):
                result = run_source_chain(
                    spec, "20260817", "stock_db", root,
                    _make_runner(root, "20260817", calls=calls),
                    _FakeEngine(published=True))
            self.assertEqual(result["status"], "skipped")
            self.assertEqual(calls, [])

    def test_full_chain_ok(self) -> None:
        from unittest import mock

        from daily_four_sources import run_source_chain
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls: list[list[str]] = []
            spec = {"source": "stk_auction", "raw_table": "raw_stk_auction",
                    "label": "stk_auction"}
            with mock.patch("daily_four_sources.git_commit_short",
                            return_value="testcommit"):
                result = run_source_chain(
                    spec, "20260817", "stock_db", root,
                    _make_runner(root, "20260817", calls=calls),
                    _FakeEngine(published=False))
            self.assertEqual(result["status"], "ok")
            self.assertIn("123", result["detail"])
            self.assertEqual(len(calls), 4)
            publish = calls[-1]
            self.assertEqual(Path(publish[1]).name, "publish_stk_auction.py")
            self.assertIn("--confirm-rows", publish)
            self.assertEqual(publish[publish.index("--confirm-rows") + 1], "123")
            self.assertIn("--apply", publish)

    def test_dry_run_failure_stops_chain(self) -> None:
        from unittest import mock

        from daily_four_sources import run_source_chain
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls: list[list[str]] = []
            spec = {"source": "kpl_list", "raw_table": "raw_kpl_list",
                    "label": "kpl_list"}
            with mock.patch("daily_four_sources.git_commit_short",
                            return_value="testcommit"):
                result = run_source_chain(
                    spec, "20260817", "stock_db", root,
                    _make_runner(root, "20260817", fail_at="backfill_",
                                 calls=calls),
                    _FakeEngine(published=False))
            self.assertEqual(result["status"], "failed")
            self.assertEqual(len(calls), 1)

    def test_stale_old_commit_dir_does_not_block(self) -> None:
        from unittest import mock

        from daily_four_sources import run_source_chain
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls: list[list[str]] = []
            reports = root / "reports"
            reports.mkdir(parents=True, exist_ok=True)
            stale = reports / "kpl_list_backfill_dry_run_20260817_20260817_oldcommit"
            stale.mkdir()
            (stale / "manifest.json").write_text(
                '{"status": "failed"}', encoding="utf-8")
            spec = {"source": "kpl_list", "raw_table": "raw_kpl_list",
                    "label": "kpl_list"}
            with mock.patch("daily_four_sources.git_commit_short",
                            return_value="testcommit"):
                result = run_source_chain(
                    spec, "20260817", "stock_db", root,
                    _make_runner(root, "20260817", calls=calls),
                    _FakeEngine(published=False))
            self.assertEqual(result["status"], "ok")
            self.assertEqual(len(calls), 4)
            self.assertTrue(
                (reports / "kpl_list_backfill_dry_run_20260817_20260817_testcommit"
                 ).is_dir())
            self.assertTrue(stale.is_dir(), "旧目录应保留（仅提示）")
