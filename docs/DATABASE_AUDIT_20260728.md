# 数据库审计报告（2026-07-28）

## 结论

数据库可连接、核心行情覆盖完整，最近数据日为 `20260727`。当前可以继续使用，但在下一次生产重跑前应先完成备份和完整性迁移。审计全程使用只读事务，尚未修改生产数据。

## 规模与覆盖

| 表 | 行数 | 日期范围 | 说明 |
|---|---:|---|---|
| `daily_price` | 17,884,806 | 19901219–20260727 | 约 5.8 GB |
| `daily_basic` | 17,747,467 | 19901219–20260727 | 约 3.0 GB |
| `stock_moneyflow` | 4,422,800 | 20210330–20260727 | 约 1.1 GB |
| `fina_indicator` | 34,769 | 20231231–20260331 | 财报期字段为 `end_date` |
| `top_list` | 11,813 | 20220809–20260727 | 龙虎榜汇总 |
| `top_list_detail` | 122,170 | 20251226–20260727 | 席位明细 |
| `strategy_picks` | 119,086 | 20260105–20260727 | 策略日志 |
| `limit_details` | 2,143 | 20251229–20260703 | 7 月 3 日后缺失 |

最新日 `20260727`：行情和估值各 5,523 只，资金流 5,193 只，龙虎榜 72 只，指数 5 条。行情的涨跌停价及连板字段无空值。

## 高优先级发现与处理

1. `fina_indicator` 实际有一百多个指标，旧更新逻辑只下载 9 列后整期替换，会丢失 `profit_dedt` 等策略依赖字段。更新器现已改为获取完整字段、与既有数据合并并在一次事务中替换。
2. `stock_basic` 含 `symbol`，旧更新器未下载该列，周更会将其清空。现已补齐。
3. `daily_price` 含 `adj_factor` 和 `is_limit`，旧日更未写入。现已下载复权因子、校验完整性并计算涨停状态。
4. “主力控盘”的历史财务查询未按公告日过滤，存在未来信息穿越。现已增加 `COALESCE(ann_date, end_date) <= 回测日`。
5. `fina_indicator` 有 4,074 个 `(ts_code,end_date)` 重复组；迁移将保留公告日最新记录后建立唯一索引。
6. `daily_price`、`daily_basic`、`stock_basic`、`tdx_concepts`、`limit_details`、`index_daily` 当前业务键无重复，但缺少唯一约束；迁移草案为这些业务键建立并发唯一索引。

## 数据语义纠正

- `daily_price.amount` 为千元，换算亿元除以 100,000。
- `daily_basic` 市值与 `stock_moneyflow` 金额为万元，换算亿元除以 10,000。
- `top_list` 与 `top_list_detail` 的买卖金额为元，换算亿元除以 100,000,000。实库中 `top_list.amount / daily_price.amount` 的中位比值为 1,000，也与 [Tushare 龙虎榜机构明细文档](https://tushare.pro/document/2?doc_id=107) 标注的“元”一致。

## 暂不自动处理

- `top_list` 按 `(trade_date,ts_code,reason)` 仍有 29 个重复组，其中只有 15 组是全字段完全重复。迁移仅删除完全重复行，不武断合并其余记录。
- `top_list_detail` 没有可靠的天然唯一键；相似席位记录可能是合法的买卖方向或上榜原因差异，因此只建普通查询索引，不做去重。
- `limit_details` 在 `20260703` 后连续缺失，且历史中 `09:25/09:30` 首封时间异常偏多。新流水线顺序已修正，但历史数据需要单独回补。
- `20260727` 的 978 条策略结果中，“回调低吸”占 859 条。当前条件（缩量且距 MA10/MA20 小于 3%）过宽。它属于业务策略选择，本轮不擅自修改阈值。

## 迁移顺序

1. 运行 `scripts/backup_database.sh`，确认 dump 可被 `pg_restore --list` 读取并保存 SHA-256。
2. 执行 `001_integrity_preflight.sql`。除已知财务重复项外，其余检查应为 0。
3. 执行 `002_dedupe_financial_and_top_list.sql`。
4. 逐条执行 `003_unique_indexes.sql`；不要包在显式事务中。
5. 执行 `004_integrity_validate.sql`。

以上第 1、3、4 步会写磁盘或修改数据库，必须获得明确授权后执行。

## 执行记录

### 2026-07-28 备份

- 文件：`backups/stock_db_before_integrity_20260728_180325.dump`
- 压缩后大小：1.8 GB
- 文件权限：`600`
- `pg_restore --list`：通过
- SHA-256：通过

### 2026-07-28 重复数据清理

- `fina_indicator`：删除 4,074 条重复记录，清理后 30,695 条，业务键重复为 0。
- `top_list`：删除 30 条全字段完全重复记录，清理后 11,783 条，全字段重复为 0。
- `top_list` 仍有 14 个 `(trade_date,ts_code,reason)` 重复组；这些行存在字段差异，按设计保留。
- 清理事务已正常提交。

### 2026-07-28 唯一索引迁移

以下 7 个唯一索引已通过 `CREATE UNIQUE INDEX CONCURRENTLY` 建立，并确认均为 `unique=true`、`valid=true`、`ready=true`：

- `uq_daily_price_code_date`（693 MB）
- `uq_daily_basic_code_date`（687 MB）
- `uq_stock_basic_code`
- `uq_tdx_concepts_code_block`
- `uq_fina_indicator_code_period`
- `uq_limit_details_code_date`
- `uq_index_daily_code_date`

迁移后复核：财务业务键重复为 0，龙虎榜全字段重复为 0。

### 2026-07-28 单日流水线验收

- `daily_price`：5,524 行/5,524 只，核心字段空值 0，重复键 0，涨停 73 只。
- `daily_basic`：5,524 行，重复键 0。
- `stock_moneyflow`：5,194 行。
- `top_list` / `top_list_detail`：85 / 909 行。
- `index_daily`：5 行。
- `fina_indicator(20260331)`：5,273 行，重复键 0；`profit_dedt` 非空 4,587 行。
- `strategy_picks`：736 行，重复键 0。其中“回调低吸”652 行，占 88.6%，确认存在策略过宽问题。
- `limit_details`：0 行。BaoStock 子进程持续高 CPU 且 17 分钟无结果，经授权终止；该步骤为可选任务，其余流水线继续成功。
- 金额单位抽样：`top_list.amount / daily_price.amount` 中位数为 1,000，继续印证前者为元、后者为千元。
- Excel 报表：13 个工作表均可导入和渲染，公式错误扫描为 0；“总览”情绪图表为空且辅助数据暴露在 `AY:AZ`，需要修复版式与图表引用。
- AI 提示词：成功生成 `reports/AI_Prompt_20260728.txt`。

### 2026-07-28 定向修复与补跑

- BaoStock 加入 8 秒 Socket 超时、120 秒总预算、单票最多 100 根分钟K线，并优化昨日成交额查询。
- 定向补跑耗时从异常的 1,033.5 秒降至 16.8 秒；成功写入 73 条涨停详情，重复键 0。
- 因 BaoStock 登录超时，本次自动降级：7 条一字板时间为 `09:25:00`，其余 66 条标记为时间未知。
- 当前 Tushare 账号没有 `limit_list_ths` 和 `kpl_list` 权限，暂不能用官方榜单替代 BaoStock。
- 总览情绪图改为稳定的双折线图，炸板率使用百分比点；图表源数据移至窄列 `O:Q`。
- 最终 Excel 使用范围由 `A:AZ` 收敛到 `A:Q`；13 个工作表全部渲染成功，公式错误扫描为 0。

### 2026-07-28 独立恢复演练

- 目标库：`stock_db_restore_test_20260728`；与生产库隔离并保留供复核。
- 恢复参数：4 个并行任务、遇错退出、忽略原对象所有者和权限，不使用覆盖模式。
- 恢复结果：17 张表全部存在，恢复库可正常查询。
- 核心精确行数与备份前审计一致：`daily_price` 17,884,806、`daily_basic` 17,747,467、`stock_moneyflow` 4,422,800、`fina_indicator` 34,769、`top_list` 11,813、`top_list_detail` 122,170、`strategy_picks` 119,086。
- 8 张关键时序表的最早/最晚日期均与审计基线一致。
- 备份前的已知重复项准确复现：`fina_indicator` 4,074 条、`top_list` 全字段完全重复 30 条，证明恢复的是迁移前正确时间点。
- 新增 `scripts/restore_database_drill.py` 和 `sql/verify_restore.sql`，后续可重复执行同一套恢复与验收流程。
