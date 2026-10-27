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
    def test_each_strategy_and_plan_retains_final_preview_notice(self):
        from openpyxl import Workbook, load_workbook
        import run_m6_daily as m6
        import run_s2_6_daily as a
        import run_s2_7_daily as bc
        meta = dict(trade_date='20261027', t1_date='20261028',
                    generated_at='2026-10-27 22:00:00', t1_source_label='fixture',
                    market_state='down', overheat_skip=False, max_board_height=5,
                    theme_leaders=0, selection='main_l1_f4', empty_reason='',
                    preview_note='kpl_list 缺失，预览', sentiment='冷', seal_med=1,
                    parallel=dict(a1=1,a2=0,a3=0,a4=0,b1=0), a1=1, bc1=1,
                    b_share_threshold=0.0161)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'base.xlsx'
            book = Workbook()
            book.active.title = '总览'
            book.active['A1'] = 'preserved overview'
            book.save(source)
            book.close()
            for module, builder in [(m6,m6.append_plan_sheets),
                    (a,a.append_a_line_sheets), (bc,bc.append_bc1_sheets)]:
                for count in (0,1):
                    with self.subTest(module=module.__name__,signal_count=count):
                        target = Path(tmp) / 'output.xlsx'
                        builder(source,target,dict(meta,signal_count=count),[],[])
                        result = load_workbook(target)
                        self.assertEqual(result['总览']['A1'].value,'preserved overview')
                        for name in (module.STRATEGY_SHEET,module.PLAN_SHEET):
                            self.assertTrue(result[name]['A1'].value.startswith('【预览】'))
                            self.assertIn('不登记正式交易', result[name]['A5'].value)
                            self.assertIn('kpl_list', result[name]['A5'].value)
                            if count == 0:
                                self.assertIn('空仓', result[name]['A5'].value)
                        result.close()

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
