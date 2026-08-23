"""strategy_terms 三线术语口径离线测试（纯常量，不连库）。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
os.environ.setdefault("STOCK_DB_URL", "postgresql+psycopg2://u:p@localhost/test")
os.environ.setdefault("TUSHARE_TOKEN", "test-token")

from strategy_terms import (  # noqa: E402
    A1_GLOSSARY,
    BC1_GLOSSARY,
    FACTOR_DEFINITIONS,
    M6_GLOSSARY,
    glossary_lines,
)


class GlossaryTest(unittest.TestCase):
    def test_lines_non_empty_and_unique(self) -> None:
        for name, lines in (("M6", M6_GLOSSARY), ("A1", A1_GLOSSARY),
                            ("BC1", BC1_GLOSSARY)):
            self.assertTrue(lines, f"{name} 术语表为空")
            self.assertTrue(all(line.strip() for line in lines))
            self.assertEqual(len(lines), len(set(lines)), f"{name} 有重复行")

    def test_bc1_superset_of_a1(self) -> None:
        self.assertTrue(set(BC1_GLOSSARY).issuperset(set(A1_GLOSSARY)))
        self.assertGreater(len(BC1_GLOSSARY), len(A1_GLOSSARY))

    def test_m6_terms_within_a1(self) -> None:
        self.assertTrue(set(M6_GLOSSARY).issubset(set(A1_GLOSSARY)))

    def test_glossary_lines_reference_key_fields(self) -> None:
        joined = "\n".join(glossary_lines(tuple(FACTOR_DEFINITIONS)))
        for token in ("ll_first_time", "111039.0", "ll_fd_amount",
                      "ll_amount", "u_member_count", "board_streak",
                      "u_market_share", "concept_u_rank", "theme_leader",
                      "theme_diffusion_ge3", "lg_imb",
                      "theme_lead_share_delta"):
            self.assertIn(token, joined, f"缺少字段引用: {token}")

    def test_unknown_key_raises(self) -> None:
        with self.assertRaises(KeyError):
            glossary_lines(("不存在的因子",))


if __name__ == "__main__":
    unittest.main()
