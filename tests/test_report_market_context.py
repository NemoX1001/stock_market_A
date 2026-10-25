import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from report_market_context import sentiment_label, turnover_description


class MarketContextTests(unittest.TestCase):
    def test_decimal_and_float_thresholds_agree(self):
        from decimal import Decimal
        self.assertEqual(sentiment_label(81, 0, 0, .4, .6),
                         sentiment_label(81, 0, 0, Decimal('.4'), Decimal('.6')))

    def test_crash_overrides_positive_promotion_and_repair(self):
        self.assertEqual(sentiment_label(100, 1, 62, .8, .9), sentiment_label(33, 9, 62, .15, .24))

    def test_risk_threshold_boundaries(self):
        neutral = sentiment_label(65, 35, 30, .1, .1)
        self.assertNotEqual(neutral, sentiment_label(64, 36, 30, .1, .1))
        self.assertNotEqual(neutral, sentiment_label(65, 35, 31, .1, .1))

    def test_no_touches_is_defined(self):
        self.assertEqual(sentiment_label(0, 0, 0, 0, 0), sentiment_label(65, 35, 30, .1, .1))

    def test_large_turnover_is_descriptive(self):
        value = turnover_description(11176)
        self.assertIn("11176", value)
        self.assertIn("沪深两市", value)
        self.assertNotIn("格局", value)

    def test_missing_turnover_is_not_zero(self):
        for amount in (None, 0, float('nan'), -1):
            self.assertIn("暂缺", turnover_description(amount))


if __name__ == '__main__':
    unittest.main()
