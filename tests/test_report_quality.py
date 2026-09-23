import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("STOCK_DB_URL", "sqlite:///:memory:")

import export_report
import generate_ai_prompt
import report_quality


class ReportQualityTests(unittest.TestCase):
    def test_source_gap_warning_never_looks_like_valid_data(self):
        warning = report_quality.source_gap_warning(
            ["limit_list_d", "stk_auction"]
        )
        self.assertIn("四源缺失", warning)
        self.assertIn("禁止作为下单依据", warning)

    def test_ai_prompt_stops_trade_plan_when_sources_are_missing(self):
        warning = report_quality.source_gap_warning(["limit_list_d"])
        notice, instruction = generate_ai_prompt.build_integrity_controls(
            warning
        )
        self.assertIn("数据完整性警告", notice)
        self.assertIn("停止生成交易计划", instruction)
        self.assertNotIn("输出明日 9:25", instruction)

    def test_sector_ranking_keeps_real_dragon(self):
        limit_frame = pd.DataFrame([{
            "block_name": "测试题材",
            "limit_count": 2,
            "max_height": 3,
            "max_turnover": 900000,
            "dragon": "测试龙头",
        }])
        flow_frame = pd.DataFrame([{
            "block_name": "测试题材",
            "net_flow": 1.5,
        }])
        queries = iter([limit_frame, flow_frame])
        with mock.patch.object(
            export_report.pd,
            "read_sql",
            side_effect=lambda *args, **kwargs: next(queries),
        ):
            ranked = export_report.get_sector_ranking(
                mock.Mock(), "20260923"
            )
        self.assertEqual(ranked.iloc[0]["dragon"], "测试龙头")

    def test_main_force_writer_drops_unimplemented_zero_lines(self):
        frame = pd.DataFrame([{
            "代码": "000001.SZ",
            "名称": "测试",
            "行业": "测试行业",
            "聚合题材": "",
            "现价": 10.0,
            "信号": "公式2(强庄)",
            "成交额(亿)": 2.0,
        }])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.xlsx"
            with pd.ExcelWriter(path, engine="openpyxl") as writer:
                export_report.write_main_force_sheet(writer, frame)
                headers = [
                    cell.value
                    for cell in writer.sheets["👹 主力控盘"][1]
                ]
        self.assertNotIn("主力线(>50)", headers)
