# 每日流水线

## 标准执行顺序

| 顺序 | 脚本 | 核心/可选 | 主要产物 |
|---:|---|---|---|
| 1 | `update_basic.py` | 周一可选 | `stock_basic` |
| 2 | `update_today_all.py` | 核心 | 行情、资金流、龙虎榜、指数 |
| 3 | `deep_fix_streak.py` | 核心 | 以官方 `up_limit` 优先计算 `daily_price.limit_times` |
| 4 | `fetch_limit_details.py` | 可选 | `limit_details` |
| 5 | `update_valuation.py` | 核心 | `daily_basic` |
| 6 | `update_fina.py` | 可选 | `fina_indicator` |
| 7 | `export_report.py` | 核心 | Excel、`strategy_picks` |
| 8 | `generate_ai_prompt.py` | 可选 | AI Prompt |

## 日期规则

- 显式传入日期时，所有支持日期的脚本使用同一个 `YYYYMMDD`。
- 未传日期时，行情脚本通过 Tushare 交易日历选择最近已收盘交易日。
- 下游脚本默认使用 `daily_price` 的最近交易日，避免周末和节假日使用自然日。
- 16:00 前执行时，不选取当日未完成行情。

## 失败规则

- 核心任务异常必须以非零退出码结束，`run_daily.py` 立即停止。
- 可选任务失败会记录在流水线结尾，但不阻止已完成的核心报表。
- API 数据为空时，核心采集脚本拒绝删除数据库旧数据。
- 资金流任何批次失败都应让整个资金流采集失败，不能把部分数据伪装成完整数据。

## 幂等规则

日增表按 `trade_date` 原子替换；同一日期重复执行不会累积旧记录。龙虎榜摘要入库前还会清除全字段完全相同的上游重复行，但保留同一股票下字段有差异的合法事件。策略选股按日期整体替换，即使本次没有选股，也会清除该日期旧结果。
