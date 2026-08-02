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

## 隔离研究流水线状态

`limit_list_d`、`kpl_list`、`kpl_concept_cons` 和 `stk_auction` 当前不属于每日正式流水线。
阶段 A 已完成只读探测，阶段 B 已建立并验收原始层结构；阶段 C 的 `kpl_list` 与
`limit_list_d` 历史均已发布并通过独立验收，`raw_kpl_concept_cons` 和 `raw_stk_auction`
仍为空。`limit_event_normalized` v1 使用独立只读入口生成本地研究 CSV；不会创建数据库
对象、修改策略结果或进入本页标准执行顺序。
每日增量、失败恢复和跨源规范化层完成前，不得把这些接口加入 `run_daily.py`。

未来接入时必须保持以下顺序：远端完整下载 → 字段/业务键/分页/单位校验 → 暂存 → 单日
原子发布 → 写入运行与分区哈希清单。任一子分区失败时保留旧分区，禁止发布部分交易日。
