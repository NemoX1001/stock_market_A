# 晋级率依赖快照与两条缺源复核

本轮只补齐上一阶段未落盘的晋级率依赖，不扩大成完整因子、策略或收益回测。所有旧契约、旧产物、正式报告和数据库数据保持不动。

## 精确依赖与实际结果

从 `multi_axis_events_20261023/replay/downstream_comparison.json` 提取全部 43 个信号日的前日首板队列，冻结 2026 个股票日查询键。保留原口径：分母是前日首板队列数量；分子按当日 `daily_price.limit_times >= 2` 计数，不以事件表 `ll_limit_times` 替代。

数据库分配事前固定：20261008/09 使用既有 `stock_research_20261021_1008_1009`，其他日期用 `stock_db`。两个连接分别建立 repeatable-read/read-only 事务，校验数据库身份、只读状态、字段 integer 类型和原始查询键；无结果驱动的跨库补缺。

实际取得 2021 行，未发生重复、额外键或非法连板数。38 个交易日依赖完整，可核验的晋级率在旧来源声明口径与新多属性观察口径下全部相同。5 天各缺一行，保留原分母，严格口径数值为 null；没有将缺失按零处理，也没有因缺项删除交易日。

| 日期 | 缺失价格键 |
| --- | --- |
| 20260831 | 600929.SH |
| 20260915 | 603400.SH |
| 20260922 | 002860.SZ |
| 20260930 | 002813.SZ |
| 20261008 | 002388.SZ |

对上述 5 键事前冻结各一次 daily 与 suspend_d 查询，预算 20 次，实际 10 次全部成功。每键 daily 均空，suspend_d 均返回 S 且 suspend_timing 为空，与全天停牌观察相符。[接口文档](https://tushare.pro/document/2?doc_id=214)定义 S/R 及日内时段字段；本轮是供应商事后重建，不冒称独立交易所核验或历史当时可得。

这些响应支持“正常停牌缺价”的解释，却不是存储字段 `daily_price.limit_times` 的值。原严格数值校验仍为 38/43；不能把解释写回为 0、沿用上一行行情，或按有利结果删掉分母。下一阶段可单独冻结“停牌首板留在原队列、当日未晋级”的研究统计规则，与“可交易队列”分母作明确区分，不能悄悄改旧口径。

## 两条 KPL 缺源

逐日选择已冻结的有效来源：有已验证候选分区则使用候选（标记未合并），否则使用冻结数据库 raw。不是只扫描旧空分区，也不是在候选和数据库中择优取值。

全部 44 个依赖日中，对 920059.BJ / 名称词“双英” / 历史代码线索 874617，以及 603337.SH / 名称词“杰克”分别扫描。均未找到相应代码、名称或旧码线索。没有同名异码记录可供解释缺口，也没有任何自动身份合并。

- 双英集团：发行人[上市公告书转载及其 PDF](https://money.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=12498493&stockid=920059)记载 20260819 在北交所上市，代码 920059；[此前半年度报告](https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=12463367&stockid=920059)显示 NEEQ 874617。缺口发生在上市后的下一交易日，只是核查线索，不证明 KPL 排除新股。20260820 有另一北交所股票 920344.BJ 三元基因的 KPL 记录，不能解释为“完全不覆盖北交所”。
- 杰克科技：发行人[更名实施公告](https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=11433385&stockid=603337)说明 20250910 起由杰克股份更名为杰克科技、代码不变。20261019 的 Z/15:00 首封与涨停价收盘边界仍需供应商解释，不能因改名或价格相等直接补 KPL、改成 U。

[KPL 文档](https://tushare.pro/document/2?doc_id=347)没有提供本次可验证的逐证券覆盖规则、新股排除期或收盘集合竞价封板定义。两个原因仍未证实，原门禁仍阻塞。相关公开[接口咨询 #1932](https://github.com/waditu/tushare/issues/1932)的本次可见内容也未给出这两个 KPL 案例的口径答复；仅作背景阅读，未发帖、追问或添加评论。本地准备了补充咨询草稿，发送需另行授权。

## 实现与复现

- `scripts/research_promotion_snapshot.py`：纯依赖计算、缺失/非法值保护与覆盖观察。
- `scripts/capture_promotion_dependencies.py`：准备、只读捕获、离线复验；原始数据不写回。
- `scripts/check_missing_promotion_prices.py`：缺失键导出的限定 API 观察，不补价格。
- `schemas/research_promotion_snapshot_v1.json`：依赖范围与缺失处理契约。
- `docs/source_gap_review_20261024.json`：来源笔记，注明公告转载及未本地归档限制。

在项目根目录运行，各输出必须为全新目录：

```bash
venv/bin/python scripts/capture_promotion_dependencies.py prepare --output reports/promotion_NEW/frozen
venv/bin/python scripts/capture_promotion_dependencies.py capture --bundle reports/promotion_NEW/frozen --output reports/promotion_NEW/capture
venv/bin/python scripts/capture_promotion_dependencies.py replay --bundle reports/promotion_NEW/frozen --capture reports/promotion_NEW/capture --output reports/promotion_NEW/replay
venv/bin/python scripts/capture_promotion_dependencies.py replay --bundle reports/promotion_NEW/frozen --capture reports/promotion_NEW/capture --output reports/promotion_NEW/offline_recheck
venv/bin/python scripts/check_missing_promotion_prices.py --replay reports/promotion_NEW/replay --output reports/promotion_NEW/missing_price_checks
```

前两个捕获步骤涉及只读数据库/API，重跑会取得新的事后快照，不应与本轮原始快照混同。离线 replay 无数据库/API访问。两次本轮 replay 三个业务文件哈希完全一致；停牌调查也可从其原始响应离线重建。

交付目录为 `reports/promotion_dependencies_20261024`。仍有两条源缺口、两个题材目录、四组来源链及完整因子快照任务；旧事件门禁仍为 5 条问题，新多属性模型仅是假设预览的 2 条。没有生成三线信号或收益，未提交或推送。
