"""三线判定线术语口径（单一事实来源，纯常量，可离线测试）。

M6 v2 / S2-6 A线 / S2-7 BC1 三份每日报告（Excel sheet 与 markdown 速览卡）
引用同一份因子定义，避免各报告口径漂移。定义与实现逐字段对应：
- 首封早   = m6_daily_signal.py is_sel_f4（ll_first_time <= 111039.0）
- 封单强   = s2_6_daily_signal.py add_a_line_markers（limit_amount_ratio >= seal_med）
- 题材扩散≥3 = m6_daily_signal.py theme_diffusion_ge3（max_u_member_count >= 3）
- 题材领涨 = m6_daily_signal.py concept_theme_features（theme_leader）
- L1/L2/L3 = board_ladder_v2.py layer_of（board_streak 分层）
- BC1 两因子 = s2_7_daily_signal.py concept_share_delta_map / load_lg_imbalance
"""

from __future__ import annotations


FACTOR_DEFINITIONS: dict[str, str] = {
    "首封早（sel_f4/F4）":
        "首次涨停封板时间 ll_first_time ≤ 冻结中位 111039.0"
        "（即 11:10:39 前首封）",
    "封单强（seal_med 中位）":
        "封单额 ÷ 当日成交额（ll_fd_amount / ll_amount）"
        "≥ 当日合格候选池（eligible）中位数",
    "题材扩散≥3（theme_diffusion_ge3）":
        "该股所属的至少一个题材，当日涨停成员数（u_member_count）≥ 3 家",
    "L1 首板层":
        "连续连板数 board_streak = 1（L2=二板、L3=三四板）",
    "题材领涨（theme_leader）":
        "该股属于当日全市场涨停家数占比（u_market_share）最大的领涨题材，"
        "且该股在该题材内按连板高度排名第 1（concept_u_rank=1）",
    "领涨题材份额日变化（theme_lead_share_delta）":
        "该股所属 hot_num 最大题材的 u_market_share 当日值 − 前一交易日值 "
        "≥ 0.0161（冻结阈值）",
    "大单净卖压反转（lg_imb≤0）":
        "lg_imb = (大单买入额 − 大单卖出额) / (大单买入额 + 大单卖出额) ≤ 0，"
        "即当日大单净卖出（结合 A1 结构赌反转）",
}


def glossary_lines(keys: tuple[str, ...]) -> list[str]:
    """按给定因子键生成「因子名：定义」行（报告 sheet 与速览卡共用）。"""
    return [f"{key}：{FACTOR_DEFINITIONS[key]}" for key in keys]


EXECUTION_RESEARCH_WARNING = (
    "执行状态：研究口径未认证。信号使用日终信息，旧收益假设当日涨停价买入；"
    "该时序不能作为真实成交依据。数据齐全及文件验收通过不代表策略可交易。"
)

M6_GLOSSARY = [EXECUTION_RESEARCH_WARNING] + glossary_lines((
    "L1 首板层", "题材领涨（theme_leader）", "首封早（sel_f4/F4）",
))

A1_GLOSSARY = [EXECUTION_RESEARCH_WARNING] + glossary_lines((
    "首封早（sel_f4/F4）", "封单强（seal_med 中位）",
    "题材扩散≥3（theme_diffusion_ge3）", "L1 首板层", "题材领涨（theme_leader）",
))

BC1_GLOSSARY = A1_GLOSSARY + glossary_lines((
    "领涨题材份额日变化（theme_lead_share_delta）", "大单净卖压反转（lg_imb≤0）",
))
