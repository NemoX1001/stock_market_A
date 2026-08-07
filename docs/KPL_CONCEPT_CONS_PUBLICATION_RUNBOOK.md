# `kpl_concept_cons` 历史数据发布与回滚手册

状态：发布计划、空目标备份、受控发布、独立验收和按 `run_id` 回滚资产已实现并通过
9 项单元测试；隔离测试库演练与生产发布均已于 2026-08-07 完成。发布语义沿用
`kpl_list` 先例，差异见 §2。本文件与 `docs/KPL_LIST_PUBLICATION_RUNBOOK.md` 配套阅读。

## 1. 冻结输入与预计写入

唯一允许使用的首轮输入目录：

```text
reports/kpl_concept_cons_backfill_dry_run_20241014_20260806_f3f87ca2ebe8/
```

已验收基线（独立验收于提交 `92ab201` 通过）：

| 项目 | 值 |
|---|---:|
| 日期范围 | 20241014–20260806 |
| 交易日/分区 | 443（含空日 1：20251028） |
| 原始行 | 4,100,070 |
| 唯一业务键 | 4,100,070 |
| 运行台账预计新增 | 1 |
| 分区台账预计新增 | 443（published 442 / empty 1） |
| 数据库预计新增合计 | 4,100,514 |
| dry-run manifest SHA-256 | `50d3ae1962ef0c89e5c87cf7ffa5abb9a30c75bce4b71ffbc6c1af97948c914a` |

发布工具会再次读取全部分区并复算请求参数、gzip、逐行源数据和汇总哈希。历史记录统一写
为 `availability_quality='unknown'`、`available_at=NULL`、
`history_quality='documented_history'`；发布前须以 Tushare 官方文档承诺范围复核
20241014 起的可查证性，未复核不得升级表述。

## 2. 发布模型

首轮发布采用“空区间追加”，不做分区替换：

- `raw_kpl_concept_cons` 的目标日期范围必须为 0 行；
- `limit_event_partitions` 不得已有同源、同区间记录；
- 不得已有区间重叠的 `kpl_concept_cons` 运行；
- dry-run manifest SHA 和计划中的 `publication_run_id` 均不得出现；
- 任一门禁不为 0 时立即拒绝，不删除或覆盖已有数据。

与 `kpl_list` 的差异：

- 业务键 `(trade_date, ts_code, con_code)`，分区键 `all_concepts`；
- 源列含保留字 `desc`，COPY/INSERT 全部显式加引号；
- 空日分区（20251028）写入 `limit_event_partitions` 时状态为 `empty`、行数 0，运行台账
  `empty_partition_count=1`、`published_partition_count=442`；
- `history_quality='documented_history'`（区别于 `kpl_list` 的 `availability_unknown`）。

一次成功发布在同一个事务中新增：1 条运行记录、443 条分区记录、4,100,070 条
`raw_kpl_concept_cons`。发布和回滚使用同一个 PostgreSQL advisory transaction lock；
默认完整装载、约束和行数校验后回滚，只有显式 `--apply` 加精确目标库名和行数确认才提交。

## 3. 资产

| 资产 | 用途 | 默认数据库行为 |
|---|---|---|
| `scripts/prepare_kpl_concept_cons_publication.py` | 全量重验输入、只读检查目标、生成预计写入计划 | 只读，0 写入 |
| `scripts/backup_kpl_concept_cons_target.py` | 证明首发前目标区间和控制记录均为空 | 只读，0 写入 |
| `scripts/publish_kpl_concept_cons.py` | 暂存 COPY、发布、自校验和回执 | 默认回滚 |
| `sql/validate_kpl_concept_cons_publication.sql` | 独立只读复核运行、分区、原始行和来源契约 | 只读，0 写入 |
| `scripts/rollback_kpl_concept_cons_publication.py` | 只删除回执指定 `run_id` 并恢复备份的空状态 | 默认回滚 |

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
venv/bin/python scripts/prepare_kpl_concept_cons_publication.py \
  reports/kpl_concept_cons_backfill_dry_run_20241014_20260806_f3f87ca2ebe8 \
  --target-database stock_db
```

计划写入 `reports/`，记录输入哈希、目标只读快照、发布 `run_id` 和精确预计写入数。随后以
计划文件生成空目标备份：

```bash
venv/bin/python scripts/backup_kpl_concept_cons_target.py \
  reports/kpl_concept_cons_publication_plan_stock_db_RUN_ID.json
```

备份目录位于 `backups/before_kpl_concept_cons_publish_*`，权限为 0700；三个 gzip 文件和
清单权限为 0600。首轮目标必须为空，因此文件只有数据库实际表头、没有数据行。

## 6. 隔离测试库演练

测试数据库名必须明确区分生产，例如：

```text
stock_db_kpl_concept_cons_publish_test_20260807
```

经授权后创建空测试库，先以 `-v dry_run=1` 演练 008，再正式创建六张空表并运行
`sql/validate_limit_event_schema.sql -v expect_empty=1`。发布脚本通过
`--target-database` 生成该测试库自己的计划和备份，不能复用生产计划。

先执行完整发布 dry-run，不提交：

```bash
venv/bin/python scripts/publish_kpl_concept_cons.py TEST_PLAN TEST_BACKUP_MANIFEST
```

通过后才执行测试库正式发布：

```bash
venv/bin/python scripts/publish_kpl_concept_cons.py TEST_PLAN TEST_BACKUP_MANIFEST \
  --apply \
  --confirm-target stock_db_kpl_concept_cons_publish_test_20260807 \
  --confirm-rows 4100070
```

使用发布回执中的 `run_id` 独立验收：

```bash
psql -h localhost -U postgres -d stock_db_kpl_concept_cons_publish_test_20260807 -W \
  -v run_id=PUBLICATION_RUN_ID \
  -v expected_rows=4100070 \
  -v expected_partitions=443 \
  -v expected_published=442 \
  -v expected_empty=1 \
  -v start_date=20241014 \
  -v end_date=20260806 \
  -f sql/validate_kpl_concept_cons_publication.sql
```

验收通过后先演练回滚但不提交：

```bash
venv/bin/python scripts/rollback_kpl_concept_cons_publication.py PUBLICATION_RECEIPT
```

再经当前测试授权执行回滚：

```bash
venv/bin/python scripts/rollback_kpl_concept_cons_publication.py PUBLICATION_RECEIPT \
  --apply \
  --confirm-target stock_db_kpl_concept_cons_publish_test_20260807 \
  --confirm-run-id PUBLICATION_RUN_ID
```

最后以 `sql/validate_limit_event_schema.sql -v expect_empty=1` 确认六张表恢复为空。测试库
保留还是删除需单独决定；删除数据库属于破坏性操作，不包含在发布演练授权内。

## 7. 隔离测试库执行记录

演练数据库：

```text
stock_db_kpl_concept_cons_publish_test_20260807
```

演练前确认同名数据库不存在；随后创建空测试库并正式执行 008 迁移（43 项约束、6 张表
0 行，`sql/validate_limit_event_schema.sql -v expect_empty=1` 通过）。过程偏差：008 的
`-v dry_run=1` 演练因两次密码输入错误未执行，正式迁移与空结构验收均通过后继续；该偏差
不影响发布资产验证（发布前另有独立 dry-run 与验收）。演练使用发布 `run_id`：

```text
7a668a4a-65a9-4ffb-8d8c-d8cf8569416d
```

关键证据均位于本机忽略目录，未纳入 Git：

| 证据 | SHA-256 |
|---|---|
| `reports/kpl_concept_cons_publication_plan_stock_db_kpl_concept_cons_publish_test_20260807.json` | `35ccad18...bb863` |
| `backups/before_kpl_concept_cons_publish_stock_db_kpl_concept_cons_publish_test_20260807_.../manifest.json` | `99103f53...954ff` |
| `reports/kpl_concept_cons_publication_stock_db_kpl_concept_cons_publish_test_20260807_..._104317.json`（发布 dry-run） | `d75bed2e...d43d1` |
| `reports/kpl_concept_cons_publication_stock_db_kpl_concept_cons_publish_test_20260807_..._105708.json`（正式测试发布） | `27d48794...25ad3` |
| `reports/kpl_concept_cons_rollback_stock_db_kpl_concept_cons_publish_test_20260807_..._120449.json`（回滚 dry-run） | `799032b9...38b8` |
| `reports/kpl_concept_cons_rollback_stock_db_kpl_concept_cons_publish_test_20260807_..._121036.json`（正式测试回滚） | `4bd51399...20e73` |

执行结果：

1. 测试库发布 dry-run 完整装载并校验 4,100,070 条原始行、443 条分区和一条运行记录后
   回滚；回执状态 `dry_run_rolled_back`。
2. 正式测试发布提交 4,100,514 条数据库记录（原始 4,100,070、分区 443、运行 1）。
   `sql/validate_kpl_concept_cons_publication.sql` 独立只读验收通过：运行状态、日期边界、
   业务键唯一、来源与哈希、`published 442 / empty 1` 分区状态和逐日行数勾稽全部通过。
3. 回滚 dry-run 后再次执行发布验收仍通过，证明未实际删除。
4. 正式回滚只删除该 `run_id` 的 4,100,514 条记录；空结构验收确认 6 张表全部恢复为 0，
   43 项约束继续有效。
5. 演练前生产计划与备份已只读生成并证明生产目标区间为空；演练未触碰生产库。

测试库当前保留供审计，不自动删除。上述计划绑定发布资产提交 `92ab201` 之后的工具链提交，
只可证明测试演练，不得改名或复用于生产发布。

## 8. 生产发布执行记录

生产库 `stock_db` 于 2026-08-07 完成全区间正式发布，发布 `run_id`：

```text
afc29a7e-88a0-4266-9aed-4225e99f9b55
```

关键证据均位于本机忽略目录，未纳入 Git：

| 证据 | SHA-256 |
|---|---|
| `reports/kpl_concept_cons_publication_plan_stock_db_afc29a7e-88a0-4266-9aed-4225e99f9b55.json`（只读发布计划，绑定提交 `da5ad71`） | `1ce20508...a08f` |
| `backups/before_kpl_concept_cons_publish_stock_db_20241014_20260806_20260807_145705/manifest.json`（空目标备份） | `756266d6...be4d` |
| `reports/kpl_concept_cons_publication_stock_db_afc29a7e88a0_20260807_150516.json`（发布 dry-run，已回滚） | `9464f69b...445e` |
| `reports/kpl_concept_cons_publication_stock_db_afc29a7e88a0_20260807_151907.json`（正式发布回执） | `20a5044c...0d95` |

执行结果：

1. 生产计划于干净提交 `da5ad71` 生成并只读验证目标区间为空（原始表/分区日志/重叠运行均
   为 0 行）；空目标备份完成，数据库写入 0。
2. 生产 dry-run 完整装载并校验 4,100,070 条原始行、443 条分区和一条运行记录后回滚；
   回执状态 `dry_run_rolled_back`，数据库写入 0。
3. 正式发布经单独授权，以 `--apply --confirm-target stock_db --confirm-rows 4100070`
   提交 4,100,514 条数据库记录（原始 4,100,070、分区 443、运行 1），回执状态
   `published`、`transaction_committed=true`。
4. 独立只读验收按 §4 命令执行（`sql/validate_kpl_concept_cons_publication.sql`），预期
   `published 442 / empty 1`、运行状态与日期边界 20241014–20260806、业务键唯一、
   来源与哈希、逐日行数勾稽全部通过。
5. 最终生产状态：`raw_kpl_concept_cons` 4,100,070 行、`limit_event_partitions` 443 行
   （442 `published` + 1 `empty`，空日 20251028）、`limit_event_ingest_runs` 1 行
   `published`。

生产回滚只允许使用正式发布回执
`reports/kpl_concept_cons_publication_stock_db_afc29a7e88a0_20260807_151907.json` 并精确
确认生产库和 `run_id`，属破坏性操作，须在出现已确认异常时再次单独授权。

## 9. 失败与回滚规则

- 计划生成后任何发布资产或文档提交变化，计划自动失效，必须重新生成；
- 发布默认整事务回滚；正式回滚仅删除回执指定 `run_id` 对应的原始行、分区和运行记录，
  不触碰其他数据；
- 回滚后目标状态必须与发布前备份完全一致，否则回滚事务整体撤销；
- 空日分区（20251028）为显式记录，验收时按 `expected_empty=1` 单独勾稽，不得静默跳过。
