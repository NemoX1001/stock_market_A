# `limit_list_d` schema v5 发布与回滚手册

状态：发布资产已冻结为提交 `a44d244` 并完成离线测试，尚未连接任何数据库，也未生成真实发布计划、备份、
发布回执或回滚回执。下一权限边界是隔离测试库发布/验收/回滚演练。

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

## 5. 事务与失败门禁

- 发布和回滚均取得 endpoint 专用 `pg_advisory_xact_lock`；
- 默认路径必须显式 `transaction.rollback()`；
- 计划、备份或执行后目标状态漂移立即失败；
- COPY 只进入事务内临时表，先验证总行数、日期数、业务键、U/D/Z、行哈希格式和逐日行数；
- 交易所回退是 `hit_source_limit=true`，不计为重试；真实重试总数单独记录为 38；
- 任一写入数与 161,958/1,615/1 不一致，整事务失败；
- 回滚只删除发布回执绑定的一个 `run_id`，发现区间内其他运行数据时拒绝继续；
- 生产计划、生产备份、生产 dry-run 和生产 `--apply` 必须分别授权。

## 6. 当前权限结论

本次仅完成文件实现、真实 dry-run 资产的本地重验和离线测试：

- 未调用 `engine_for_database()`；
- 未读取生产或测试数据库；
- 未生成真实发布计划或备份；
- 数据库修改 0 行。
