# `stk_auction` 历史数据发布与回滚手册

状态：发布工具链（共享校验、发布计划、空目标备份、受控发布、独立只读验收、回滚）已
实现并通过离线测试；全区间 dry-run 与独立验收已完成（提交 `f907774`）。隔离测试库
发布/回滚演练已完成（2026-08-07，`run_id` `320b0c36-20ed-4613-b0df-ca85414dc6c3`，
独立验收 12/12），生产发布已完成（2026-08-07，`run_id`
`75bcd700-5d84-4203-a457-cb5300dc2d25`，原始 2,908,410 行、分区 376、运行 1）。
发布语义沿用 `kpl_concept_cons` 先例，差异见 §2。

## 1. 冻结输入与预计写入

唯一允许使用的首轮输入目录：

```text
reports/stk_auction_backfill_dry_run_20250116_20260806_f907774cb495/
```

已验收基线（独立验收于提交 `f907774` 通过）：

| 项目 | 值 |
|---|---:|
| 日期范围 | 20250116–20260806 |
| 交易日/分区 | 376（空日 0） |
| 原始行 | 2,908,410 |
| 唯一业务键 | 2,908,410 |
| 运行台账预计新增 | 1 |
| 分区台账预计新增 | 376（published 376 / empty 0） |
| 数据库预计新增合计 | 2,908,787 |
| dry-run manifest SHA-256 | `e2e26e3ead785905ca4b59200faf8f82cbc60644a5ca33e4b123e91bedc412bc` |

发布工具会再次读取全部分区并复算请求参数、gzip、逐行源数据和汇总哈希。历史记录统一写
为 `availability_quality='unknown'`、`available_at=NULL`、
`history_quality='documented_history'`；发布前须以 Tushare 官方文档承诺范围复核
20250116 起的可查证性，未复核不得升级表述。

## 2. 发布模型

首轮发布采用“空区间追加”，不做分区替换：

- `raw_stk_auction` 的目标日期范围必须为 0 行；
- `limit_event_partitions` 不得已有同源、同区间记录；
- 不得已有区间重叠的 `stk_auction` 运行；
- dry-run manifest SHA 和计划中的 `publication_run_id` 均不得出现；
- 任一门禁不为 0 时立即拒绝，不删除或覆盖已有数据。

与 `kpl_concept_cons` 的差异：

- 业务键 `(trade_date, ts_code)`，分区键 `all_instruments`；
- 源列无保留字，字段为接口原值：`vol` 股、`amount` 元、`float_share` 万股、
  `turnover_rate`/`volume_ratio` 为百分数/倍数，无换算；
- 返回股票、ETF、可转债等全部证券，原始层不按代码前缀删减；
- 本区间无空日（`empty_partition_count=0`），空日逻辑保留以兼容未来区间；
- `history_quality='documented_history'`、`availability_quality='unknown'`。

一次成功发布在同一个事务中新增：1 条运行记录、376 条分区记录、2,908,410 条
`raw_stk_auction`。发布和回滚使用同一个 PostgreSQL advisory transaction lock；
默认完整装载、约束和行数校验后回滚，只有显式 `--apply` 加精确目标库名和行数确认才提交。

## 3. 资产

| 资产 | 用途 | 默认数据库行为 |
|---|---|---|
| `scripts/prepare_stk_auction_publication.py` | 全量重验输入、只读检查目标、生成预计写入计划 | 只读，0 写入 |
| `scripts/backup_stk_auction_target.py` | 证明首发前目标区间和控制记录均为空 | 只读，0 写入 |
| `scripts/publish_stk_auction.py` | 暂存 COPY、发布、自校验和回执 | 默认回滚 |
| `sql/validate_stk_auction_publication.sql` | 独立只读复核运行、分区、原始行和来源契约 | 只读，0 写入 |
| `scripts/rollback_stk_auction_publication.py` | 只删除回执指定 `run_id` 并恢复备份的空状态 | 默认回滚 |

计划绑定当前干净 Git 提交和六个发布资产 SHA-256。代码、文档提交或脚本发生变化后，旧
计划自动失效；必须重新生成计划和备份，不能修改 JSON 绕过。

## 4. 权限边界

以下阶段分别授权：

1. 生成生产库只读计划与本地空目标备份：数据库 0 写入；
2. 创建隔离测试库并部署 008 结构；
3. 在测试库执行发布 dry-run、正式测试发布、独立验收和正式测试回滚；
4. 测试记录固化后，重新生成生产计划与备份；
5. 生产发布单独授权；生产回滚仅在发布异常且再次明确授权时执行。

生成脚本和文档不授权任何数据库写入。测试库授权也不自动扩展为生产授权。

## 5. 只读计划与目标备份

必须先提交全部发布资产并保持工作树干净。生成计划：

```bash
cd /home/xin_1001/workspace/stock_data
venv/bin/python scripts/prepare_stk_auction_publication.py \
  reports/stk_auction_backfill_dry_run_20250116_20260806_f907774cb495 \
  --target-database stock_db
```

计划写入 `reports/`，记录输入哈希、目标只读快照、发布 `run_id` 和精确预计写入数。随后以
计划文件生成空目标备份：

```bash
venv/bin/python scripts/backup_stk_auction_target.py \
  reports/stk_auction_publication_plan_stock_db_RUN_ID.json
```

备份目录位于 `backups/before_stk_auction_publish_*`，权限为 0700；三个 gzip 文件和
清单权限为 0600。首轮目标必须为空，因此文件只有数据库实际表头、没有数据行。

## 6. 隔离测试库演练

测试数据库名必须明确区分生产，例如：

```text
stock_db_stk_auction_publish_test_20260807
```

经授权后创建空测试库，先以 `-v dry_run=1` 演练 008，再正式创建六张空表并运行
`sql/validate_limit_event_schema.sql -v expect_empty=1`。发布脚本通过
`--target-database` 生成该测试库自己的计划和备份，不能复用生产计划。

先执行完整发布 dry-run，不提交：

```bash
venv/bin/python scripts/publish_stk_auction.py TEST_PLAN TEST_BACKUP_MANIFEST
```

通过后才执行测试库正式发布：

```bash
venv/bin/python scripts/publish_stk_auction.py TEST_PLAN TEST_BACKUP_MANIFEST \
  --apply \
  --confirm-target stock_db_stk_auction_publish_test_20260807 \
  --confirm-rows 2908410
```

使用发布回执中的 `run_id` 独立验收：

```bash
psql -h localhost -U postgres -d stock_db_stk_auction_publish_test_20260807 -W \
  -v run_id=PUBLICATION_RUN_ID \
  -v expected_rows=2908410 \
  -v expected_partitions=376 \
  -v expected_published=376 \
  -v expected_empty=0 \
  -v start_date=20250116 \
  -v end_date=20260806 \
  -f sql/validate_stk_auction_publication.sql
```

验收通过后先演练回滚但不提交：

```bash
venv/bin/python scripts/rollback_stk_auction_publication.py PUBLICATION_RECEIPT
```

再经当前测试授权执行回滚：

```bash
venv/bin/python scripts/rollback_stk_auction_publication.py PUBLICATION_RECEIPT \
  --apply \
  --confirm-target stock_db_stk_auction_publish_test_20260807 \
  --confirm-run-id PUBLICATION_RUN_ID
```

最后以 `sql/validate_limit_event_schema.sql -v expect_empty=1` 确认六张表恢复为空。测试库
保留还是删除需单独决定；删除数据库属于破坏性操作，不包含在发布演练授权内。

## 7. 隔离测试库执行记录

- 演练数据库：`stock_db_stk_auction_publish_test_20260807`（保留供审计）。
- 008 迁移 dry-run 与正式迁移通过；空结构验收通过（43 项约束、6 表 0 行）。
- 发布 `run_id`：`320b0c36-20ed-4613-b0df-ca85414dc6c3`（2026-08-07）。测试库计划
  SHA-256 `c3e8f9be...758ca`。
- 发布 dry-run：完整装载 2,908,410 行后回滚（回执 `..._171634.json`）。
- 正式测试发布：提交 2,908,787 条（原始 2,908,410、分区 376、运行 1），回执
  `reports/stk_auction_publication_stock_db_stk_auction_publish_test_20260807_320b0c3620ed_20260807_172233.json`
  （SHA-256 `f8e4fe6c...9cd51`），状态 `published`、`transaction_committed=true`。
- 独立只读验收 12/12 通过：raw 2,908,410 / 唯一键 2,908,410 / 分区 376（published 376 /
  empty 0）/ 运行 1；manifest SHA-256 `e2e26e3e...c412bc`。
- 回滚 dry-run 未删除（回执 `..._173038.json`，SHA-256 `1ea6f70a...6942`）；正式回滚按
  `run_id` 删除 2,908,787 条（回执 `..._173233.json`，SHA-256 `9e723370...ca46`）。
- 空结构验收恢复 6 表 0 行。生产库未触碰；生产计划与备份待本记录提交后重新生成。

## 8. 生产发布执行记录

- 演练记录固化于提交 `842234e` 后重新生成生产计划（SHA-256 `56e73ed8...9a0`）与空目标
  备份（`backups/before_stk_auction_publish_stock_db_20250116_20260806_20260807_174554/`，
  manifest SHA-256 `e5f41f09...da79`，目标区间 0 行）。
- 生产 dry-run 完整装载 2,908,410 行后回滚（回执 `..._174952.json`，SHA-256
  `ef73ca1e...da2c`，状态 `dry_run_rolled_back`、未提交）。
- 经单独授权正式发布：`--apply --confirm-target stock_db --confirm-rows 2908410`，提交
  2,908,787 条（原始 2,908,410、分区 376、运行 1），回执
  `reports/stk_auction_publication_stock_db_75bcd7005d84_20260807_175802.json`
  （SHA-256 `058b15b5...8bad`），`run_id` `75bcd700-5d84-4203-a457-cb5300dc2d25`，
  状态 `published`、`transaction_committed=true`。
- 独立只读验收通过：`raw_stk_auction` 2,908,410 行、分区 376（published 376 / empty 0）、
  运行 1；`expected_rows=2908410 / expected_partitions=376 / expected_published=376 /
  expected_empty=0 / 20250116-20260806` 全部勾稽一致（12/12）。
- 生产回滚只允许使用本正式回执并精确确认生产库和 `run_id`，属破坏性操作，须在出现
  已确认异常时再次单独授权。

## 9. 失败与回滚规则

- 计划生成后任何发布资产或文档提交变化，计划自动失效，必须重新生成；
- 发布默认整事务回滚；正式回滚仅删除回执指定 `run_id` 对应的原始行、分区和运行记录，
  不触碰其他数据；
- 回滚后目标状态必须与发布前备份完全一致，否则回滚事务整体撤销；
- `stk_auction` 是 9:25 最终集合竞价结果，约在 9:26–9:29 可取得；发布仅固化原始值，
  盘中决策时成交模型必须从 9:30 连续竞价开始，`availability_quality='unknown'` 的历史
  字段默认禁止用于盘中选股。
