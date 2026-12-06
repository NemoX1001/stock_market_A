# 多属性事件模型：独立研究版 v1

## 为什么另建版本

生产 `limit_event_normalized_v1` 把涨停 U、跌停 D、炸板 Z 视为互斥事件；本研究分开保存供应商收盘类声明、炸板路径声明、开板观察与价格边界事实。一个股票日可以同时有跌停收盘声明与盘中炸板声明，不能简单删去其中一个。

[Tushare 的 KPL 文档](https://tushare.pro/document/2?doc_id=347)列出涨停、自然涨停、跌停、炸板和竞价五种榜单标签及时间字段，但并未为本研究提供完整收盘竞价/封单判定规则。新维度映射是明确版本化的研究解释，不冒称供应商或交易所认证。旧涨跌停接口文档入口在本次浏览中未提供可核验的正文，未用它证明 Z 的收盘定义。

## 模型约束

- `provider_close_claims`：limit_list_d U/D，以及 KPL 涨停/自然涨停/跌停的研究映射；这是来源声明，不等于独立价格认证。
- `upper_failed_source_claim`：保留原 Z/炸板来源声明，不强制等价于“收盘在涨跌停价格之间”。
- `upper_opening_observed`：炸板来源声明，或 U 行上报正的开板次数。D 行开板次数描述跌停开板，不能拿来充作涨停开板；U 行开板后回封也不等于收盘炸板。
- `close_price_state`：仅在有有效 daily/stk_limit 原始响应时计算 UPPER/LOWER/INSIDE，否则 UNKNOWN。价格相等不证明封单、可成交性或历史可用性。
- 原事件 hash、原 U/D/Z、原冲突标识、原标签和时间断言都保留；没有改写原始或生产归一化行。

对旧冲突的兼容解释只限于：原 LL 为 Z，KPL 恰为炸板+跌停（可另有竞价），双源齐备，无金额/涨幅异常或时间逆序，且精确有效的 OHLC 与涨跌停价显示触及上下限、收盘在下限。没有价格证据、相反 U/D 声明、源缺口、异常或价格不符时，不自动解释通过。这是一般形状约束，不按股票名、收益或有利结果选例。

## 冻结与复验

实现是 `scripts/research_multi_axis_events.py`，契约是 `schemas/research_multi_axis_events_v1.json`，测试是 `tests/test_research_multi_axis_events.py`。`scripts/replay_multi_axis_events.py` 完全离线，先冻结新代码、消费者代码和旧产物哈希，随后重建旧身份与五条事件问题的基线，再计算并列模型和下游敏感性。没有 SQL、API 抓取、信号或收益流程。

```bash
venv/bin/python scripts/replay_multi_axis_events.py prepare \
  --output reports/multi_axis_NEW/frozen
venv/bin/python scripts/replay_multi_axis_events.py replay \
  --bundle reports/multi_axis_NEW/frozen --output reports/multi_axis_NEW/replay
venv/bin/python scripts/replay_multi_axis_events.py replay \
  --bundle reports/multi_axis_NEW/frozen --output reports/multi_axis_NEW/offline_recheck
```

每个输出目录必须是新的。变更已冻结代码后必须另建冻结版本，不能重算旧清单冒称原实验。

## 完整窗口实测

验收目录 `reports/multi_axis_events_20261023`：4315 条事件、44 个依赖日、43 个信号日全部保留。现有成对价格证据只覆盖 12 个定向案例，其余 4303 条价格状态明确 UNKNOWN；不把定向核验冒充全市场价格覆盖。

三条兼容解释：20260814 京投发展 600683.SH、20260914 瑞尔特 002790.SZ、20261022 新亚制程 002388.SZ。它们分别触及上下限、收盘在跌停价；原 Z/炸板路径保留，同时识别 D 收盘类声明。

仅在独立假设性范围敏感性中，阻塞从 5 降为 2：纳入 4132、ST 排除 181、缺源阻塞 2。旧 v3 范围仍为 4129/181/5，未改门禁或生产部署。两条缺源仍是 20260820 双英集团 920059.BJ、20261019 杰克科技 603337.SH。后者即使收盘价等于涨停价，也不把 Z 强改 U。

| 日期 | 旧非 ST 跌停计数 | 多属性来源声明计数 | 炸板路径计数 |
| --- | ---: | ---: | ---: |
| 20260814 | 9 | 10 | 19，未变 |
| 20260914 | 15 | 16 | 30，未变 |
| 20261022 | 48 | 49 | 23，未变 |

各维度可重叠，不能将 U+D+炸板当成互斥股票总数。开板观察数是另一指标，也不能替换原炸板率。

整个窗口的涨停集合、炸板声明集合、最高板高度、原炸板比例均未变化。43 个信号日的前日首板集合及其对应 `daily_price.limit_times >= 2` 晋级分子依赖完全相同。没有完整冻结的价格表连板快照，本步不输出或认证实际晋级率；事件表 `ll_limit_times` 不被偷换为价格表字段。三天跌停计数变动没有跨越 `>30` 的情绪阈值，但这不是完整策略结果不变的证明。

## 未完成边界

本模型仍是已知案例驱动的回顾性研究。两个题材目录、四组来源链、完整因子/行情快照与两条缺源仍需处理。没有未见样本收益验证，也没有重跑三线信号、仓位或执行收益。下一阶段应先核验两条源覆盖差异并冻结完整因子依赖，再决定是否采纳模型；正式报告接入与新前瞻观察必须另行验收，不能凭本敏感性预览直接发布。
