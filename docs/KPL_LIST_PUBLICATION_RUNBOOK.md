# `kpl_list` 历史数据发布与回滚手册

状态：发布计划、空目标备份、受控发布、独立验收和按 `run_id` 回滚资产已经实现；隔离
测试库发布/验收/回滚演练已于 2026-07-31 全部通过。生产库同日完成 dry-run、正式发布
和 11 项独立只读验收，现有 578,056 条 `raw_kpl_list`、2,078 条分区记录和一条运行记录。
测试库恢复为空并保留；生产回滚仍须再次明确授权。

## 1. 冻结输入与预计写入

唯一允许使用的首轮输入目录：

```text
reports/kpl_list_backfill_dry_run_20180102_20260728_0a8da04d16fc/
```

已验收基线：

| 项目 | 值 |
|---|---:|
| 日期范围 | 20180102–20260728 |
| 交易日/分区 | 2,078 |
| 原始行 | 578,056 |
| 唯一业务键 | 578,056 |
| 运行台账预计新增 | 1 |
| 分区台账预计新增 | 2,078 |
| 数据库预计新增合计 | 580,135 |
| dry-run 汇总 SHA-256 | `295b795bd6e79db9adea98939d48eaeebdb38dbcf406be4719d2b5c124d9f643` |

发布工具会再次读取全部分区并复算请求参数、gzip、逐行源数据和汇总哈希。历史记录统一
写为 `availability_quality='unknown'`、`available_at=NULL`、
`history_quality='availability_unknown'`，不得升级为当时真实可得。

## 2. 发布模型

首轮发布采用“空区间追加”，不做分区替换：

- `raw_kpl_list` 的目标日期范围必须为 0 行；
- `limit_event_partitions` 不得已有同源、同区间记录；
- 不得已有区间重叠的 `kpl_list` 运行；
- dry-run manifest SHA 和计划中的 `publication_run_id` 均不得出现；
- 任一门禁不为 0 时立即拒绝，不删除或覆盖已有数据。

一次成功发布在同一个事务中新增：

1. 一条 `limit_event_ingest_runs`；
2. 2,078 条 `limit_event_partitions`，每个交易日一个 `all_tags` 分区；
3. 578,056 条 `raw_kpl_list`。

发布和回滚使用同一个 PostgreSQL advisory transaction lock，避免两个进程并发检查空状态
后同时写入。发布默认执行完整 COPY、约束和行数校验后回滚；只有显式 `--apply` 加精确目标
库名和行数确认才提交。

## 3. 资产

| 资产 | 用途 | 默认数据库行为 |
|---|---|---|
| `scripts/prepare_kpl_list_publication.py` | 全量重验输入、只读检查目标、生成预计写入计划 | 只读，0 写入 |
| `scripts/backup_kpl_list_target.py` | 证明首发前目标区间和控制记录均为空 | 只读，0 写入 |
| `scripts/publish_kpl_list.py` | 暂存 COPY、发布、自校验和回执 | 默认回滚 |
| `sql/validate_kpl_list_publication.sql` | 独立只读复核运行、分区、原始行和来源契约 | 只读，0 写入 |
| `scripts/rollback_kpl_list_publication.py` | 只删除回执指定 `run_id` 并恢复备份的空状态 | 默认回滚 |

计划绑定当前干净 Git 提交和五个发布脚本 SHA-256。代码、文档提交或脚本发生变化后，旧计划
自动失效；必须重新生成计划和备份，不能修改 JSON 绕过。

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
python scripts/prepare_kpl_list_publication.py \
  reports/kpl_list_backfill_dry_run_20180102_20260728_0a8da04d16fc \
  --target-database stock_db
```

计划写入 `reports/`，记录输入哈希、目标只读快照、发布 `run_id` 和精确预计写入数。随后以
计划文件生成空目标备份：

```bash
python scripts/backup_kpl_list_target.py \
  reports/kpl_list_publication_plan_stock_db_RUN_ID.json
```

备份目录位于 `backups/before_kpl_list_publish_*`，权限为 0700；三个 gzip 文件和清单权限
为 0600。首轮目标必须为空，因此文件只有数据库实际表头、没有数据行；哈希和只读状态用来
证明发布前状态，而不是用口头描述代替备份。

## 6. 隔离测试库演练

测试数据库名必须明确区分生产，例如：

```text
stock_db_kpl_publish_test_20260731
```

经授权后创建空测试库，先以 `-v dry_run=1` 演练 008，再正式创建六张空表并运行
`sql/validate_limit_event_schema.sql -v expect_empty=1`。发布脚本通过 `--target-database`
生成该测试库自己的计划和备份，不能复用生产计划。

先执行完整发布 dry-run，不提交：

```bash
python scripts/publish_kpl_list.py TEST_PLAN TEST_BACKUP_MANIFEST
```

通过后才执行测试库正式发布：

```bash
python scripts/publish_kpl_list.py TEST_PLAN TEST_BACKUP_MANIFEST \
  --apply \
  --confirm-target stock_db_kpl_publish_test_20260731 \
  --confirm-rows 578056
```

使用发布回执中的 `run_id` 独立验收：

```bash
psql -h localhost -U postgres -d stock_db_kpl_publish_test_20260731 -W \
  -v run_id=PUBLICATION_RUN_ID \
  -v expected_rows=578056 \
  -v expected_partitions=2078 \
  -v start_date=20180102 \
  -v end_date=20260728 \
  -f sql/validate_kpl_list_publication.sql
```

验收通过后先演练回滚但不提交：

```bash
python scripts/rollback_kpl_list_publication.py PUBLICATION_RECEIPT
```

再经当前测试授权执行回滚：

```bash
python scripts/rollback_kpl_list_publication.py PUBLICATION_RECEIPT \
  --apply \
  --confirm-target stock_db_kpl_publish_test_20260731 \
  --confirm-run-id PUBLICATION_RUN_ID
```

最后以 `sql/validate_limit_event_schema.sql -v expect_empty=1` 确认六张表恢复为空。测试库保留
还是删除需单独决定；删除数据库属于破坏性操作，不包含在发布演练授权内。

## 7. 2026-07-31 隔离测试库执行记录

演练数据库：

```text
stock_db_kpl_publish_test_20260731
```

演练前确认同名数据库不存在。随后依次完成 008 迁移 dry-run、正式迁移和空结构验收：
缺失表、字段、索引均为 0，43 项约束有效，6 张表均为 0 行。演练使用发布 `run_id`：

```text
0502d9b0-adda-4690-b634-31939c0da8ad
```

关键证据均位于本机忽略目录，未纳入 Git：

| 证据 | SHA-256 |
|---|---|
| `reports/kpl_list_publication_plan_stock_db_kpl_publish_test_20260731.json` | `f2cf619d8b2cad0e4c93c9d8a863de8fe75d60e141b751900a31601f607a9be5` |
| `backups/before_kpl_list_publish_stock_db_kpl_publish_test_20260731_20180102_20260728_20260731_085950/manifest.json` | `20ccaf978baec7b7b265323c4dbd76643de922e948a20517ef1d85a0950e21aa` |
| `reports/kpl_list_publication_stock_db_kpl_publish_test_20260731_0502d9b0adda_20260731_090113.json`（发布 dry-run） | `793f5e6019643723c485dd344678af095389a9faed5c20d5ed1ac6a4ebd1dfcf` |
| `reports/kpl_list_publication_stock_db_kpl_publish_test_20260731_0502d9b0adda_20260731_090309.json`（正式测试发布） | `054d500fb6158880a62d6e89e7e8cf9da0cb21a52ce4f07cd88650acaeb579d1` |
| `reports/kpl_list_rollback_stock_db_kpl_publish_test_20260731_0502d9b0adda_20260731_090513.json`（回滚 dry-run） | `f078c7dcd95e1bcf8a1fb03f8be22ee746dd81bfeab252f794aac99b0fd6eb34` |
| `reports/kpl_list_rollback_stock_db_kpl_publish_test_20260731_0502d9b0adda_20260731_090646.json`（正式测试回滚） | `96a97a8761e644dcca31160e56111fcc469794a89b13e3b5fc1501d3d61e755e` |

执行结果：

1. 发布 dry-run 完整装载并校验 578,056 条原始行、2,078 条分区和一条运行记录后回滚；
   独立查询确认 6 张表仍为空。
2. 正式测试发布提交 580,135 条数据库记录。独立 SQL 的 11 项检查全部通过，包括日期
   范围、业务键唯一性、来源哈希、分区行数和运行状态。
3. 回滚 dry-run 后再次执行发布验收，11 项仍全部通过，证明未实际删除。
4. 正式回滚只删除该 `run_id` 的 580,135 条记录；空结构验收确认 6 张表全部恢复为 0，
   43 项约束继续有效。
5. 演练前后均独立查询生产库 `stock_db.raw_kpl_list=0`，生产库未被触碰。

测试库当前保留供审计，不自动删除。上述计划绑定发布资产提交 `3e89aee`，只可证明测试
演练，不得改名或复用于生产发布。

## 8. 2026-07-31 生产发布执行记录

测试演练和文档提交会改变 Git 提交，因此生产发布前必须重新生成 `stock_db` 计划和备份。
本次生产计划绑定干净提交 `591f0df`，发布 `run_id` 为：

```text
5120fe37-5036-4a86-af46-f1cd60dfeb48
```

生产证据均位于本机忽略目录，未纳入 Git：

| 证据 | SHA-256 |
|---|---|
| `reports/kpl_list_publication_plan_stock_db_5120fe37-5036-4a86-af46-f1cd60dfeb48.json` | `129c46e9067e888207b09c068f88252a3d24f5df436e7789ba68c5640d104d37` |
| `backups/before_kpl_list_publish_stock_db_20180102_20260728_20260731_091328/manifest.json` | `1674a20137d2ea171d47c6aed64f7f02e8e739c7919532c064600f69592e118d` |
| `reports/kpl_list_publication_stock_db_5120fe375036_20260731_092109.json`（生产 dry-run） | `801c77f466e9b6072047e6b6563e8f960da7ea64efa62972c4857239e42d1410` |
| `reports/kpl_list_publication_stock_db_5120fe375036_20260731_092438.json`（正式生产发布） | `1dce8c53d16766b802c30f21a47f6b6bcd6ff0c7c9724600eb63ff971ae5d6a3` |

执行结果：

1. 计划生成和定向备份均在生产只读事务中完成；发布前目标区间、分区、重叠运行、相同
   manifest 和相同 `run_id` 均为 0。
2. 生产 dry-run 完整装载 580,135 条记录并通过内部校验，随后强制回滚；独立空结构查询
   确认 6 张表和指定 `run_id` 均无残留。
3. 经单独授权正式提交 578,056 条原始行、2,078 条分区记录和一条运行记录。
4. `sql/validate_kpl_list_publication.sql` 在独立只读事务中执行；运行状态、日期边界、来源
   与哈希、业务键唯一性、分区发布状态和行数勾稽等 11 项检查全部通过。
5. 运行记录状态为 `published`，失败分区为 0；历史数据继续标记
   `availability_quality='unknown'` 和 `history_quality='availability_unknown'`。

发布已成功，不自动回滚。回滚只允许使用正式发布回执并精确确认生产库和上述 `run_id`；
该破坏性操作不包含在发布授权内，必须在出现已确认异常时再次单独授权。

## 9. 失败与回滚规则

以下任一情况立即停止，不修改计划或备份：

- Git、发布脚本、输入 manifest、summary 或任一分区哈希变化；
- 目标区间、同源分区或重叠运行不再为空；
- 备份表头、行数、文件哈希或计划哈希不一致；
- COPY 后行数、交易日、业务键或侧车每日行数无法勾稽；
- PostgreSQL 字段类型、非负约束、外键或唯一键拒绝数据；
- 写入后的运行、分区或原始行计数与计划不一致；
- 独立 SQL 任一检查失败。

发布事务失败会整体回滚。发布成功后的回滚只接受已提交回执，并核验目标 `run_id` 的
578,056 条原始行、2,078 条分区和一条运行记录；若区间出现其他运行的数据，回滚拒绝执行。
回滚删除顺序为原始行、分区日志、运行日志，三者位于同一事务中。
