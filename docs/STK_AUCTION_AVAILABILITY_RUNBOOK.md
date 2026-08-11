# `stk_auction` 竞价 `available_at` 回填演练与发布手册

状态：回填工具链（共享校验 + 计划/备份/发布/回滚/独立验收 5 个 CLI + 验收 SQL）已实现
并通过 30 项离线测试（2026-08-10，全量 313 项通过，提交 `117db8f`）；本文档为隔离测试
库演练与生产发布的执行手册。语义与设计依据见
`docs/STK_AUCTION_AVAILABILITY_BACKFILL_DESIGN.md`（D6 修订，v1.1 数据能力版本），
发布链路沿用 `stk_auction` 首轮发布先例（`docs/STK_AUCTION_PUBLICATION_RUNBOOK.md`），
差异见 §2。

## 1. 冻结输入与回填语义

本回填没有“待发布数据目录”，输入就是生产 `stock_db` 中已发布的 `raw_stk_auction`
历史行本身：

| 项目 | 值 |
|---|---:|
| 表 | `raw_stk_auction`（生产 `stock_db`） |
| 日期范围 | 20250116–20260806 |
| 交易日 | 376（空日 0） |
| 行数 | 2,908,410 |
| 变更列 | `availability_quality`: `unknown` → `documented`；`available_at`: `NULL` → `09:29:00+08` |
| 不变列 | 全部数值列、`ts_code`、`trade_date`、`ingest_run_id`、`fetched_at`、`source_endpoint`、`source_row_hash`、`history_quality` |

取值口径：`available_at = (to_date(trade_date,'YYYYMMDD') + TIME '09:29:00')
AT TIME ZONE 'Asia/Shanghai'`（9:26–9:29 可得窗口的保守末端，PIT 安全）。
`availability_quality='documented'` 表示“按 Tushare 官方文档规则声明可得”，与未来持续
采集行的 `observed`（实测）严格区分。

## 2. 回填模型（与首轮发布的差异）

- 只做“溯源列 UPDATE”，不新增行、不删除行、不替换分区：预计写入 = 2,908,410 行
  UPDATE + 1 条运行台账（`limit_event_ingest_runs`），无分区台账写入
  （`published_partition_count=0 / empty_partition_count=0`）；
- 运行台账：`run_mode='backfill'`、`status='published'`、
  `source_parameters.operation='availability_quality_backfill'`、
  `request_count=0`、`received_row_count=written_row_count=2908410`；
- 无需 schema 迁移：`availability_quality`/`available_at`/`history_quality` 列、
  枚举取值与 CHECK 约束在 `sql/migrations/008_create_limit_event_raw_schema.sql` 中
  已存在（本回填不修改约束）；
- 发布前断言：全表 `availability_quality='unknown' AND available_at IS NULL`
  （异常 0 行）；发布后断言：全表 `documented` 且 `available_at` 逐行等于
  `09:29:00+08`（异常 0 行）；
- 与 `kpl_concept_cons` / `stk_auction` 首轮发布相同的三重确认纪律：默认整事务回滚，
  仅 `--apply` + 精确目标库名 + 精确行数才提交；计划绑定干净 Git 提交与脚本 SHA-256。

## 3. 资产

| 资产 | 用途 | 默认数据库行为 |
|---|---|---|
| `scripts/prepare_stk_auction_availability_plan.py` | 只读生成回填发布计划（绑定提交与脚本哈希、行数、日期范围、目标值） | 只读，0 写入 |
| `scripts/backup_stk_auction_availability_target.py` | 发布前备份受影响行（业务键 + 溯源列 + `source_row_hash`），目标区间必须全 `unknown` | 只读，0 写入 |
| `scripts/publish_stk_auction_availability.py` | 同事务 UPDATE + 写运行台账 + 自校验 + 回执 | 默认回滚 |
| `scripts/verify_stk_auction_availability.py` | 独立只读验收器：库表与备份 gzip 流式逐行复算（业务键、`source_row_hash` 未变、`documented`、`available_at` 规则） | 只读，0 写入 |
| `sql/validate_stk_auction_availability.sql` | 独立只读 SQL 验收（运行台账、行数、业务键、日期边界、0 `unknown` 残留、`available_at` 规则、哈希格式、`history_quality`） | 只读，0 写入 |
| `scripts/rollback_stk_auction_availability.py` | 按发布回执 `run_id` 精确回滚（恢复 `unknown`/`NULL` 并删除本回填运行台账记录） | 默认回滚 |

计划绑定当前干净 Git 提交和全部发布资产 SHA-256；代码、文档提交或脚本变化后旧计划
自动失效，必须重新生成计划和备份，不能修改 JSON 绕过。

## 4. 权限边界

以下阶段分别授权：

1. 生成测试库只读计划与本地备份：数据库 0 写入；
2. 创建隔离测试库、执行 008 迁移、从生产灌入 `raw_stk_auction` 快照；
3. 在测试库执行回填 dry-run、正式测试回填、独立验收和正式测试回滚；
4. 测试记录固化后，重新生成生产计划与备份；
5. 生产 dry-run、生产正式回填分别单独授权；生产回滚仅在出现已确认异常且再次明确
   授权时执行。

测试库授权不自动扩展为生产授权。生成脚本和本文档不授权任何数据库写入。

## 5. 隔离测试库演练

测试数据库名必须明确区分生产，例如：

```text
stock_db_stk_auction_availability_test_20260810
```

前置条件：全部回填资产与本文档已提交、工作树干净（工具在生成计划和执行前都会再次
校验）；本文档提交后再生成计划，保证计划绑定包含本文档的提交。

### 5.1 创建空测试库并部署 008 结构

```bash
createdb -h localhost -U postgres -W stock_db_stk_auction_availability_test_20260810

# 先以 dry_run=1 演练，再正式创建六张空表
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -v dry_run=1 -f sql/migrations/008_create_limit_event_raw_schema.sql
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -f sql/migrations/008_create_limit_event_raw_schema.sql

# 空结构验收（43 项约束、6 表 0 行）
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -v expect_empty=1 -f sql/validate_limit_event_schema.sql
```

### 5.2 从生产灌入回填目标快照

回填对象是生产已发布的 `raw_stk_auction`，直接以 `pg_dump` 数据快照灌入测试库最忠实。
`raw_stk_auction.ingest_run_id` 外键引用 `limit_event_ingest_runs(run_id,
source_endpoint)`，因此必须连同运行台账一起导出；`pg_dump` 会按依赖顺序先写运行台账。
（备选：从冻结 dry-run 目录 `reports/stk_auction_backfill_dry_run_20250116_
20260806_f907774cb495/` 重建，但需手工补建运行台账与分区记录，不推荐。）

```bash
pg_dump -h localhost -U postgres -d stock_db --data-only \
  -t limit_event_ingest_runs -t raw_stk_auction \
  > /tmp/stk_auction_availability_prod_snapshot.sql

psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -f /tmp/stk_auction_availability_prod_snapshot.sql
```

灌入后先做只读前置确认（预期 2,908,410 / 376 / unknown 2,908,410 / documented 0）：

```bash
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -c "SELECT count(*) AS total,
             count(DISTINCT trade_date) AS trade_dates,
             count(*) FILTER (WHERE availability_quality='unknown'
                              AND available_at IS NULL) AS unknown_null,
             count(*) FILTER (WHERE availability_quality='documented') AS documented
      FROM raw_stk_auction"
```

### 5.3 生成测试库计划（绑定新提交）

```bash
cd /home/xin_1001/workspace/stock_data
venv/bin/python scripts/prepare_stk_auction_availability_plan.py \
  --target-database stock_db_stk_auction_availability_test_20260810
```

计划写入 `reports/stk_auction_availability_plan_stock_db_stk_auction_availability_
test_20260810_<RUN_ID>.json`，记录目标只读快照、回填 `run_id` 和精确预计写入数
（raw 2,908,410 / runs 1），数据库写入 0。

### 5.4 只读目标备份

```bash
venv/bin/python scripts/backup_stk_auction_availability_target.py \
  reports/stk_auction_availability_plan_stock_db_stk_auction_availability_test_20260810_<RUN_ID>.json
```

备份目录位于 `backups/before_stk_auction_availability_stock_db_stk_auction_
availability_test_20260810_20250116_20260806_<时间戳>/`，内含 `raw_stk_auction.csv.gz`
（业务键 + 溯源列 + `source_row_hash`）与 `manifest.json`，权限 0700/0600；目标区间
必须全 `unknown`，否则拒绝。

### 5.5 发布 dry-run（默认整事务回滚）

```bash
venv/bin/python scripts/publish_stk_auction_availability.py \
  reports/stk_auction_availability_plan_stock_db_stk_auction_availability_test_20260810_<RUN_ID>.json \
  backups/before_stk_auction_availability_stock_db_stk_auction_availability_test_20260810_20250116_20260806_<时间戳>/manifest.json
```

通过后（回执状态 `rolled_back`、数据库写入 0）才执行测试库正式回填：

```bash
venv/bin/python scripts/publish_stk_auction_availability.py \
  reports/stk_auction_availability_plan_stock_db_stk_auction_availability_test_20260810_<RUN_ID>.json \
  backups/before_stk_auction_availability_stock_db_stk_auction_availability_test_20260810_20250116_20260806_<时间戳>/manifest.json \
  --apply \
  --confirm-target stock_db_stk_auction_availability_test_20260810 \
  --confirm-rows 2908410
```

回执写入 `reports/stk_auction_availability_stock_db_stk_auction_availability_test_
20260810_<run_id>_<时间戳>.json`，记录 `run_id`、状态 `published`、
`transaction_committed=true`。

### 5.6 独立只读验收（双轨）

先用验收器逐行复算（不信任清单声明，绑定冻结提交）：

```bash
venv/bin/python scripts/verify_stk_auction_availability.py \
  reports/stk_auction_availability_plan_stock_db_stk_auction_availability_test_20260810_<RUN_ID>.json \
  backups/before_stk_auction_availability_stock_db_stk_auction_availability_test_20260810_20250116_20260806_<时间戳>/manifest.json \
  --run-id <发布RUN_ID>
```

再用独立 SQL 验收：

```bash
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -v run_id=<发布RUN_ID> \
  -v expected_rows=2908410 \
  -v expected_trade_dates=376 \
  -v start_date=20250116 \
  -v end_date=20260806 \
  -f sql/validate_stk_auction_availability.sql
```

验收要点（全部 PASS）：运行台账 1 条（backfill / published / operation=
`availability_quality_backfill` / request_count=0）、raw 2,908,410、唯一业务键
2,908,410、日期边界 20250116–20260806、`unknown` 残留 0、`documented` 全量、
`available_at=09:29:00+08` 全行一致、`source_row_hash` 格式、`history_quality` 保持
`documented_history`。

### 5.7 回滚演练

先演练不提交：

```bash
venv/bin/python scripts/rollback_stk_auction_availability.py \
  reports/stk_auction_availability_stock_db_stk_auction_availability_test_20260810_<run_id>_<时间戳>.json
```

经当前测试授权正式回滚：

```bash
venv/bin/python scripts/rollback_stk_auction_availability.py \
  reports/stk_auction_availability_stock_db_stk_auction_availability_test_20260810_<run_id>_<时间戳>.json \
  --apply \
  --confirm-target stock_db_stk_auction_availability_test_20260810 \
  --confirm-run-id <发布RUN_ID>
```

回滚后确认恢复原状（预期 total 2,908,410 / unknown 2,908,410 / documented 0 /
回填运行台账 0）：

```bash
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -c "SELECT count(*) AS total,
             count(*) FILTER (WHERE availability_quality='unknown'
                              AND available_at IS NULL) AS unknown_null,
             count(*) FILTER (WHERE availability_quality='documented') AS documented
      FROM raw_stk_auction"
psql -h localhost -U postgres -d stock_db_stk_auction_availability_test_20260810 -W \
  -c "SELECT count(*) FROM limit_event_ingest_runs
      WHERE source_parameters->>'operation' = 'availability_quality_backfill'"
```

测试库保留供审计；删除数据库属于破坏性操作，不包含在演练授权内。

## 6. 生产发布流程（待单独授权）

1. 演练记录固化（提交）后，重新生成生产计划与备份：
   `prepare_stk_auction_availability_plan.py --target-database stock_db` → 备份；
2. 生产 dry-run（默认回滚，回执 `rolled_back`）；
3. 正式回填仅允许
   `--apply --confirm-target stock_db --confirm-rows 2908410`；
4. 独立只读验收（`verify_stk_auction_availability.py` + psql 双轨）；
5. 登记 CHANGELOG/PROJECT_STATUS/TECHNICAL_INDEX，并把本手册 §7 执行记录补齐；
6. 生产回滚只允许使用正式回执并精确确认生产库与 `run_id`，属破坏性操作，须在出现
   已确认异常时再次单独授权。

## 7. 失败与回滚规则

- 计划生成后任何发布资产或文档提交变化，计划自动失效，必须重新生成计划与备份；
- 发布/回滚默认整事务回滚；回滚仅恢复回执指定 `run_id` 对应行的
  `unknown`/`NULL` 并删除该回填运行台账，不触碰其他数据；
- 回滚后目标状态必须与备份完全一致（全 `unknown`/`NULL`、行数 2,908,410），否则
  回滚事务整体撤销；
- 同一计划只能成功 `--apply` 一次；重复执行会因目标状态不再是全 `unknown` 被拒绝；
- 回填只解锁“历史竞价数据盘中可得性”声明：回测中 `available_at=09:29` 保证
  “决策时点 ≥ 可得时点”，竞价字段仅用于 9:29 后、9:30 买入决策；真实前向模拟仍以
  人工 9:25 竞价记录为唯一执行反馈源。

## 8. 执行记录

### 隔离测试库演练（2026-08-10/11，第 3 轮收口）

- 测试库：`stock_db_stk_auction_availability_test_20260810`（保留供审计）。
- 008 迁移 dry-run 与正式迁移通过；空结构验收 43 项约束、6 表 0 行通过。
- 生产快照灌入：`limit_event_ingest_runs` 4 行 + `raw_stk_auction` 2,908,410 行；
  前置确认 total 2,908,410 / trade_dates 376 / unknown 2,908,410 / documented 0。
- 三轮演练与验收 SQL 修复：第 1 轮（`66d8ebde`）发现最终聚合因 CTE 作用域报
  `relation "checks" does not exist`；第 2 轮（`45be6c65`）临时表方案被只读事务
  禁止（`cannot execute CREATE TABLE AS in a read-only transaction`）；第 3 轮
  （`58019d5c`）采用重复 `checks` CTE 先例修复后收口（提交 `ad0a7ea`）。
- 第 3 轮关键记录：
  - 计划：`reports/stk_auction_availability_plan_stock_db_stk_auction_availability_test_20260810_58019d5c-5701-4a07-aed5-e27a34e4da33.json`
    （绑定提交 `ad0a7ea`；plan SHA-256 `af20e43b...52f3`）；
  - 备份：`backups/before_stk_auction_availability_stock_db_stk_auction_availability_test_20260810_20250116_20260806_20260810_233013/`
    （backup SHA-256 `912afc4f...63f9`；目标区间 2,908,410 行全 `unknown/NULL`）；
  - 发布 dry-run：回执
    `reports/stk_auction_availability_stock_db_stk_auction_availability_test_20260810_58019d5c5701_20260810_233353.json`，
    状态 `rolled_back`；
  - 正式回填：回执
    `reports/stk_auction_availability_stock_db_stk_auction_availability_test_20260810_58019d5c5701_20260810_233747.json`，
    `run_id` `58019d5c-5701-4a07-aed5-e27a34e4da33`，status `published`、
    `transaction_committed=true`；raw 2,908,410 / trade_dates 376 / runs 1；
  - 独立验收器：rows/keys/hash_matches 均 2,908,410；`available_at` 规则
    `09:29:00 Asia/Shanghai`、quality `documented`、库表与备份逐行一致；数据库写入 0；
  - psql 独立验收：10 项检查全部 `t`（run_record / raw_row_count /
    raw_unique_business_keys / raw_trade_dates / raw_date_bounds / unknown_residue /
    documented_count / available_at_rule / source_row_hash_format /
    history_quality_preserved），聚合 `all_checks_passed=t`，输出“独立只读验收通过”；
  - 正式回滚：回执
    `reports/stk_auction_availability_rollback_stock_db_stk_auction_availability_test_20260810_58019d5c5701_20260811_082043.json`，
    status `rolled_back`、`transaction_committed=true`；重复回滚调用被“回滚前必须全
    `documented`”防御性拒绝（预期行为）；
  - 恢复确认：total 2,908,410 / unknown_null 2,908,410 / documented 0 /
    backfill_runs 0。
- 生产库未触碰；生产计划与备份待本记录提交后重新生成，并需单独授权执行生产
  dry-run 与正式发布（§6）。

### 生产发布（2026-08-11）

- 演练记录固化（提交 `07d67e0`）后重新生成生产计划与备份：
  - 计划：`reports/stk_auction_availability_plan_stock_db_fa3d940e-67a6-47c2-8d55-22832095649c.json`
    （绑定提交 `07d67e0`；plan SHA-256 `dfcf1727...812f`）；
  - 备份：`backups/before_stk_auction_availability_stock_db_20250116_20260806_20260811_085807/`
    （backup SHA-256 `a051c4f1...44d7`；目标区间 2,908,410 行全 `unknown/NULL`）；
  - 生产前置确认：total 2,908,410 / trade_dates 376 / unknown 2,908,410 /
    documented 0 / 回填台账 0。
- 生产 dry-run：回执
  `reports/stk_auction_availability_stock_db_fa3d940e67a6_20260811_091123.json`，
  状态 `rolled_back`、未提交。
- 正式回填（单独授权）：`--apply --confirm-target stock_db --confirm-rows 2908410`，
  回执 `reports/stk_auction_availability_stock_db_fa3d940e67a6_20260811_092804.json`，
  `run_id` `fa3d940e-67a6-47c2-8d55-22832095649c`，status `published`、
  `transaction_committed=true`；raw 2,908,410 / trade_dates 376 / runs 1。
- 双轨独立验收通过：验收器 rows/keys/hash_matches 均 2,908,410、`available_at` 规则
  `09:29:00 Asia/Shanghai`、quality `documented`、库表与备份逐行一致、数据库写入 0；
  psql 独立验收 10 项检查全部 `t`、聚合 `all_checks_passed=t`（输出“独立只读验收
  通过”）。
- 生产回滚仅允许使用本正式回执并精确确认生产库与 `run_id`，属破坏性操作，须在
  出现已确认异常时再次单独授权。
