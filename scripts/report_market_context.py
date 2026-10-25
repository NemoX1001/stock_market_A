"""Shared presentation rules for Excel and AI daily reports."""
from math import isfinite


def sentiment_label(zt, broken, down_limits, promotion_rate, repair_rate):
    """Rates are fractions; preserve the AI report's existing risk priority."""
    promotion_rate, repair_rate = float(promotion_rate), float(repair_rate)
    touched = zt + broken
    if (touched and broken / touched > .35) or down_limits > 30:
        return "退潮冰点 (慎接力)"
    if promotion_rate > .4 and zt > 80:
        return "情绪高潮 (持股/兑现)"
    if repair_rate > .6:
        return "修复回暖 (做反包)"
    return "震荡轮动 (试错)"


def turnover_description(amount_yi):
    if amount_yi is None or not isfinite(float(amount_yi)) or float(amount_yi) <= 0:
        return "沪深两市成交额数据暂缺"
    return f"沪深两市成交额 {float(amount_yi):.0f} 亿（量能不代表涨跌方向）"
