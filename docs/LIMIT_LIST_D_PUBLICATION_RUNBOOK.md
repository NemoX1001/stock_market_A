# `limit_list_d` schema v5 发布与回滚手册

状态：隔离测试库全流程演练和生产正式发布均已完成。生产发布绑定干净提交 `20a797c`，
正式写入 163,574 行并通过 17 项独立只读验收；生产 `raw_limit_list_d` 现有 161,958 行。
生产回滚未执行，仍是独立权限边界。
**2026-08-16 已执行生产首次回滚**：0814 增量 run `dbc3ffb9` 回滚后整段
20260729–20260814 重发（run `a5062328`），当前 `raw_limit_list_d` 163,505 行，
详见 §11。

测试基线：12 项专项离线测试通过；全套 85 项中 81 项通过，4 项 PostgreSQL 集成测试按
设计跳过。

## 1. 冻结来源

唯一候选来源：

```text
reports/limit_list_d_backfill_dry_run_20191128_20260728_30be30c314e5/
```

冻结数据：

| 项目 | 值 |
|---|---:|
| schema | 5 |
| 交易日 | 1,615 |
| 原始行/唯一业务键 | 161,958 / 161,958 |
| U/D/Z | 99,648 / 25,334 / 36,976 |
| 分区采集请求 | 4,886 |
| schema v5 继承会话请求 | 1（仅交易日历，不作为源采集总数） |
| 交易所回退分区 | 1 |
| 真实重试 | 38 |
| 时间倒序/零时间/零行情占位 | 6 / 9 / 9 |

dry-run manifest SHA-256：
`27ac82615d4244f74866be6cefe2f5f7a39f46a64f7fe22ea8cbbb2361d96379`。

发布台账的 `request_count` 使用 4,886 次分区采集请求。schema v5 继承会话的 1 次请求只用于
重新取得交易日历，不能用它替代原始数据取得成本。

## 2. 发布资产

| 资产 | 作用 | 默认数据库行为 |
|---|---|---|
| `scripts/limit_list_d_publication.py` | 统一哈希、清单、目标状态和备份校验 | 导入不连接数据库 |
| `scripts/prepare_limit_list_d_publication.py` | 只读检查目标并生成绑定提交/哈希的计划 | 只读事务 |
| `scripts/backup_limit_list_d_target.py` | 证明首发目标、分区和运行台账为空 | 只读事务 |
| `scripts/publish_limit_list_d.py` | COPY 暂存、完整校验并事务发布 | 默认回滚；`--apply` 才提交 |
| `sql/validate_limit_list_d_publication.sql` | 发布后独立只读验收 | `BEGIN TRANSACTION READ ONLY` |
| `scripts/rollback_limit_list_d_publication.py` | 精确删除一个 `run_id` | 默认回滚；`--apply` 才提交 |

所有计划和回执均冻结发布脚本集合 SHA-256。发布工具只接受：

- `status=complete` 的 schema v5；
- 全部 1,615 个分区和 161,958 行均带 schema v4 完整来源证明；
- 下载脚本、summary、gzip、侧车和逐行哈希可复算；
- 质量计数与分区汇总一致；
- 目标区间、目标 endpoint 分区、重叠运行、相同 manifest 和目标 run_id 全为空。

## 3. 预计写入

首次发布必须精确写入：

| 表 | 行数 |
|---|---:|
| `limit_event_ingest_runs` | 1 |
| `limit_event_partitions` | 1,615 |
| `raw_limit_list_d` | 161,958 |
| 合计 | 163,574 |

原始表业务键为 `(trade_date, ts_code, limit)`。`limit` 在 SQL 中始终引用为 `"limit"`。
2019 年记录写入 `pre_documented_history`；2020 年起写入 `documented_history`；全部历史记录
使用 `availability_quality='unknown'` 且 `available_at=NULL`。

零行情占位原值仍写入原始表，但运行台账冻结 6/9/9 质量计数，并明确规范化研究层必须
排除 9 条零行情占位。

## 4. 隔离测试库演练命令

以下命令仅作为下一阶段手册，本次尚未执行。

生成计划（连接隔离库只读）：

```bash
python scripts/prepare_limit_list_d_publication.py \
  reports/limit_list_d_backfill_dry_run_20191128_20260728_30be30c314e5 \
  --target-database 隔离测试库名
```

生成空目标备份（连接隔离库只读）：

```bash
python scripts/backup_limit_list_d_target.py 发布计划.json
```

发布 dry-run，执行完整暂存与写入后整事务回滚：

```bash
python scripts/publish_limit_list_d.py 发布计划.json 备份目录/manifest.json
```

正式提交到隔离库必须同时确认数据库名和 161,958 行：

```bash
python scripts/publish_limit_list_d.py 发布计划.json 备份目录/manifest.json \
  --apply \
  --confirm-target 隔离测试库名 \
  --confirm-rows 161958
```

独立只读验收：

```bash
psql -X -d 隔离测试库名 \
  -v run_id=发布运行UUID \
  -v expected_rows=161958 \
  -v expected_partitions=1615 \
  -v start_date=20191128 \
  -v end_date=20260728 \
  -v expected_reversed=6 \
  -v expected_zero_time=9 \
  -v expected_zero_market=9 \
  -v expected_fallback_partitions=1 \
  -v expected_retries=38 \
  -v expected_request_count=4886 \
  -f sql/validate_limit_list_d_publication.sql
```

回滚 dry-run：

```bash
python scripts/rollback_limit_list_d_publication.py 已提交发布回执.json
```

正式回滚隔离库必须同时确认数据库和原发布 `run_id`：

```bash
python scripts/rollback_limit_list_d_publication.py 已提交发布回执.json \
  --apply \
  --confirm-target 隔离测试库名 \
  --confirm-run-id 发布运行UUID
```

## 5. 每日增量发布

首轮全量发布（提交 `20a797c`，161,958 行 / 1,615 日）之后，新交易日通过无继承的
schema v5 dry-run 追加到已发布区间之后：

1. 单日回填 dry-run（工具只按目标区间检查是否已存在，不再要求全表为空）：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20260814 20260814
```

2. 生成发布计划（只读，发布模式自动识别为 `incremental`）：

```bash
python scripts/prepare_limit_list_d_publication.py \
  reports/limit_list_d_backfill_dry_run_20260814_20260814_<hash> \
  --target-database stock_db
```

3. 备份空目标区间（只读）：

```bash
python scripts/backup_limit_list_d_target.py \
  reports/limit_list_d_publication_plan_stock_db_<run_id>.json
```

4. 发布 dry-run（整事务回滚）：

```bash
python scripts/publish_limit_list_d.py 发布计划.json 备份目录/manifest.json
```

5. 正式追加，必须同时确认数据库名和目标行数：

```bash
python scripts/publish_limit_list_d.py 发布计划.json 备份目录/manifest.json \
  --apply \
  --confirm-target stock_db \
  --confirm-rows <目标行数>
```

6. 独立只读验收（按 run_id 与区间，与首轮同一 SQL）：

```bash
psql -X -d stock_db \
  -v run_id=发布运行UUID \
  -v expected_rows=<目标行数> \
  -v expected_partitions=<目标日数> \
  -v start_date=20260814 \
  -v end_date=20260814 \
  -v expected_reversed=0 \
  -v expected_zero_time=0 \
  -v expected_zero_market=0 \
  -v expected_fallback_partitions=<按 dry-run 侧车> \
  -v expected_retries=<按 dry-run 侧车> \
  -v expected_request_count=<按 dry-run 清单> \
  -f sql/validate_limit_list_d_publication.sql
```

增量不变量：dry-run 无继承（`inherited_partition_count=0`、`inherited_rows=0`、
summary `inherited=False`）；目标区间在 `raw_limit_list_d`/`limit_event_partitions`
中必须为空且无重叠运行；`start_date` 必须严格晚于已发布最大 `trade_date`（只允许
追加尾部，不允许在已发布区间中间插入）；计划记录 `publication_mode=incremental`，
备份/publish/回滚仍按同一 run_id 区间约束执行。

## 6. 事务与失败门禁

- 发布和回滚均取得 endpoint 专用 `pg_advisory_xact_lock`；
- 默认路径必须显式 `transaction.rollback()`；
- 计划、备份或执行后目标状态漂移立即失败；
- COPY 只进入事务内临时表，先验证总行数、日期数、业务键、U/D/Z、行哈希格式和逐日行数；
- 交易所回退是 `hit_source_limit=true`，不计为重试；真实重试总数单独记录为 38；
- 任一写入数与 161,958/1,615/1 不一致，整事务失败；
- 回滚只删除发布回执绑定的一个 `run_id`，发现区间内其他运行数据时拒绝继续；
- 生产计划、生产备份、生产 dry-run 和生产 `--apply` 必须分别授权。

## 7. 当前权限结论

隔离测试库演练和生产发布均已闭环。生产回滚未执行；若将来确需回滚，必须单独授权并在
提交 `20a797c` 的干净目录中使用本次正式发布回执，精确确认生产数据库名和发布 `run_id`。

## 8. 2026-08-01/02 隔离测试库执行记录

演练使用发布资产提交 `925365e5815f1a362136a819c0f661d2355dea61` 和全新数据库：

```text
stock_db_limit_list_d_publish_test_20260801
```

创建前确认同名数据库不存在。随后依次完成 008 迁移 dry-run、正式迁移和空结构验收：
6 张表、43 项有效约束和 11 个必需索引全部通过，六表初始均为 0 行。发布 `run_id` 为：

```text
76ea6884-a8a0-48da-80aa-9523c0c30256
```

关键证据位于本机 Git 忽略目录：

| 证据 | SHA-256 |
|---|---|
| `reports/limit_list_d_publication_plan_stock_db_limit_list_d_publish_test_20260801_76ea6884-a8a0-48da-80aa-9523c0c30256.json` | `f31f5e813437d4a2b7a013cb289fd7beffb112fb870b6f8f76c206b9f77e5fd7` |
| `backups/before_limit_list_d_publish_stock_db_limit_list_d_publish_test_20260801_20191128_20260728_20260801_235609/manifest.json` | `bef3bb066d283cb06ddfaa37d56b56b4b3420e6d2d9731447ab19bc6f23a38d4` |
| `reports/limit_list_d_publication_stock_db_limit_list_d_publish_test_20260801_76ea6884a8a0_20260801_235735.json`（发布 dry-run） | `9169c043051311f869e0bf8935790db6534a8764c3a62bae3b6ad119323e1a04` |
| `reports/limit_list_d_publication_stock_db_limit_list_d_publish_test_20260801_76ea6884a8a0_20260801_235854.json`（正式测试发布） | `82807fb24553bc52d3667d72b12a459fe8f19ba2256c0b915156000704d93e3a` |
| `reports/limit_list_d_rollback_stock_db_limit_list_d_publish_test_20260801_76ea6884a8a0_20260802_000036.json`（回滚 dry-run） | `7a3bb1db63db24ad441aa853f521abbb089389737a64ce2f0013ef7786f7cd08` |
| `reports/limit_list_d_rollback_stock_db_limit_list_d_publish_test_20260801_76ea6884a8a0_20260802_000152.json`（正式测试回滚） | `f58c8a9d2234345a6321e37d402443cd4c6dc253fdf169dbc16df0bbf41d2485` |

执行结果：

1. 发布 dry-run 在单事务内装载并校验原始 161,958 行、分区 1,615 行、运行 1 行，随后
   强制回滚；独立查询确认六表仍为空。
2. 正式测试发布提交 163,574 行。独立只读 SQL 的 17 项检查全部通过，包括 1,615 个
   交易日、U/D/Z、业务键、来源哈希、6/9/9 质量计数、1 个交易所回退、38 次历史重试、
   4,886 次分区请求以及外来运行隔离。
3. 回滚 dry-run 后独立确认 `1 / 1,615 / 161,958` 行仍完整存在，证明未误提交删除。
4. 正式回滚只删除上述 `run_id` 的 163,574 行；最终空结构验收确认六表均为 0，43 项
   约束和 11 个必需索引保持完整。
5. 演练前后生产库均通过只读事务核对：`raw_limit_list_d=0`、
   `raw_kpl_list=578056`，生产库未发生写入。

测试库当前保留供审计；删除数据库属于破坏性操作，不包含在本次授权内。

## 9. 2026-08-02 生产发布执行记录

生产计划绑定提交 `20a797c16fc2bc0f117c659dd4c144344c96f07d`，发布 `run_id` 为：

```text
0e99c3c6-a442-4bf4-962f-fdce0ff94b09
```

生产证据位于本机 Git 忽略目录：

| 证据 | SHA-256 |
|---|---|
| `reports/limit_list_d_publication_plan_stock_db_0e99c3c6-a442-4bf4-962f-fdce0ff94b09.json` | `37ddc92fad12bcd09b2a0047918277e2d68d8e3eba72ec3bcd705fe271683c0f` |
| `backups/before_limit_list_d_publish_stock_db_20191128_20260728_20260802_001755/manifest.json` | `4f18542470f68b148d7fa340ebdaca1af5fb66d06acc9cd35ccdfbd6404084b4` |
| `reports/limit_list_d_publication_stock_db_0e99c3c6a442_20260802_002337.json`（生产 dry-run） | `f42f806d1bcf2c385b50d85398a42341d00ae34a80b6c9e87273a532c4c544a3` |
| `reports/limit_list_d_publication_stock_db_0e99c3c6a442_20260802_201543.json`（正式生产发布） | `d569d35111096aa39581ed0a5fa1a19140fb001fe92aa4861c086e437ef5401a` |

执行结果：

1. 计划和备份均在生产只读事务中确认目标为空，数据库修改 0 行。
2. 生产 dry-run 事务内完整写入并校验 163,574 行后强制回滚；独立复核确认
   `raw_limit_list_d`、对应分区和运行记录仍为 0，`raw_kpl_list=578056`。
3. 正式发布提交原始 161,958 行、分区 1,615 行、运行 1 行，共 163,574 行。
4. 独立 SQL 的 17 项只读验收全部通过：日期 20191128–20260728、1,615 个交易日、
   161,958 个唯一业务键、6/9/9 质量计数、1 个交易所回退、38 次历史重试、4,886 次
   分区请求、失败分区 0、外来运行 0。
5. 最终生产只读基线为 `raw_limit_list_d=161958`、`limit_list_d` 分区 1,615、运行 1、
   `raw_kpl_list=578056`。本次未接入规范化研究层或 `run_daily.py`。

## 10. 2026-08-15 每日增量发布执行记录

首个增量发布绑定提交 `224a277a9f7fa4e52c4a4b728509f4f71942a06bc`，追加
`20260814` 一个交易日，发布 `run_id` 为：

```text
dbc3ffb9-3c7c-480b-953f-b33e7a5789b1
```

生产证据位于本机 Git 忽略目录：

| 证据 | 值 |
|---|---|
| dry-run | `reports/limit_list_d_backfill_dry_run_20260814_20260814_793801ddeef9/`（91 行 / 91 唯一键 / 4 次请求） |
| 发布计划 | `reports/limit_list_d_publication_plan_stock_db_dbc3ffb9-3c7c-480b-953f-b33e7a5789b1.json`（`publication_mode=incremental`） |
| 发布前备份 | `backups/before_limit_list_d_publish_stock_db_20260814_20260814_20260815_222735/` |
| 发布 dry-run 回执 | `reports/limit_list_d_publication_stock_db_dbc3ffb93c7c_20260815_222916.json` |
| 正式发布回执 | `reports/limit_list_d_publication_stock_db_dbc3ffb93c7c_20260815_222929.json` |

执行结果：

1. 计划与备份均在生产只读事务中确认目标区间为空（`published_max_trade_date=
   20260728`，run `start_date=20260814` 通过尾部追加不变量）。
2. 发布 dry-run 事务内完整写入 91 行后强制回滚。
3. 正式发布提交原始 91 行、分区 1 行、运行 1 行，共 93 行。
4. 独立 SQL 17 项只读验收全部通过：U/D/Z=63/9/19、质量计数 0/0/0、
   交易所回退 0、重试 0、分区请求 3、外来运行 0。
5. M6 每日信号 `20260814` 打通：pool=60 / eligible=0 / signals=0 /
   market_state=up（此前因事件层无当日数据报错）。
## 11. 2026-08-16 生产首次回滚 + 整段重发（缺口闭合 20260729–20260814）

背景：§10 的 0814 增量（run `dbc3ffb9-3c7c-480b-953f-b33e7a5789b1`）之后发现
20260729–20260813 共 12 个交易日 `raw_limit_list_d` 缺数据（事件层退化为 kpl
单源、U 事件全 `source_gap`），M6 每日信号与窗口重放均受影响。按拍板方案①：
回滚 0814 增量，整段 20260729–20260814 一次追加重发。

回滚（生产首次回滚；回滚工具绑定计划提交 `224a277`，临时 detached 检出执行后
切回 `main`；证据位于 Git 忽略目录）：

| 证据 | 值 |
|---|---|
| 回滚 dry-run 回执 | `reports/limit_list_d_rollback_stock_db_dbc3ffb93c7c_20260816_084851.json` |
| 正式回滚回执 | `reports/limit_list_d_rollback_stock_db_dbc3ffb93c7c_20260816_085023.json` |
| 回滚范围 | run `dbc3ffb9` 的 91 行 raw + 1 分区 + 1 运行台账（共 93 行） |

回滚后状态：`raw_limit_list_d=161958`、max=20260728、limit_list_d 分区 1,615、
仅剩初始 run `0e99c3c6`。

整段重发（绑定当前提交 `68d83b7`）：

| 证据 | 值 |
|---|---|
| 整段回补 dry-run | `reports/limit_list_d_backfill_dry_run_20260729_20260814_68d83b716cd8/`（13 日 / 1,547 行 / 1,547 唯一键 / 40 次请求，manifest SHA-256 `8c936ad1...a7605`） |
| 发布计划 | `reports/limit_list_d_publication_plan_stock_db_a5062328-2500-41e4-9354-caea9280fb34.json`（`publication_mode=incremental`） |
| 发布前备份 | `backups/before_limit_list_d_publish_stock_db_20260729_20260814_20260816_091441/` |
| 发布 dry-run 回执 | `reports/limit_list_d_publication_stock_db_a50623282500_20260816_092251.json` |
| 正式发布回执 | `reports/limit_list_d_publication_stock_db_a50623282500_20260816_092454.json` |

执行结果：

1. 整段回补 dry-run 一次取数完成：1,547 行（缺口 12 日 1,456 行 + 0814 的 91 行）/
   40 次请求（39 分区 + 1 交易日历），质量计数 0/0/0。
2. 发布 dry-run 事务内完整写入 1,547 行后强制回滚。
3. 正式发布提交 raw 1,547 行 + 分区 13 行 + 运行 1 行（run `a5062328`）。
4. 独立 SQL 17 项只读验收全部通过：1,547 唯一业务键 / 13 交易日 / 来源与逐行
   哈希 / 质量计数 0/0/0 / 交易所回退 0 / 重试 0 / 分区请求 39 / 外来运行 0。
5. 最终状态：`raw_limit_list_d=163505`（161,958 + 1,456 + 91）、max=20260814、
   两段运行台账（`0e99c3c6` 全量 + `a5062328` 缺口段），`dbc3ffb9` 已清除。
6. M6 窗口外重放复跑（20260729–20260814）：数据缺口日=0；2 个题材领涨信号
   （20260803 利欧股份 L2、20260807 方正科技 L2）T+1 竞价均高于挂单价 → 默认
   不可买，main/sel_f4 可成交均 0 笔；证据
   `reports/m6_window_evidence_20260729_20260814_68d83b716cd8_20260816_093603/`
   独立验收通过（`frozen=False`）。
