# 涨停事件原始层迁移手册

状态：迁移资产已准备，生产数据库尚未执行。本文只描述阶段 B 的结构备份、迁移、验收和
空结构回滚；不包含任何历史数据回补。

## 1. 变更范围

迁移 `008_create_limit_event_raw_schema.sql` 只新增以下 6 张表，不修改现有表：

| 表 | 用途 | 迁移后初始行数 |
|---|---|---:|
| `limit_event_ingest_runs` | 接口运行、版本、数量和错误台账 | 0 |
| `limit_event_partitions` | 分区请求、校验、发布和哈希审计 | 0 |
| `raw_limit_list_d` | 涨停、跌停、炸板原始数据 | 0 |
| `raw_kpl_list` | 开盘啦榜单原始数据 | 0 |
| `raw_kpl_concept_cons` | 历史题材成分原始数据 | 0 |
| `raw_stk_auction` | 全证券集合竞价原始数据 | 0 |

业务键、字段、单位和可用时间规则见 `docs/DATA_DICTIONARY.md`。迁移不会修改
`daily_price`、`limit_details`、`strategy_picks` 或 `run_daily.py`。

## 2. 授权边界

以下动作必须分开授权：

1. 创建迁移前结构备份：写本地 `backups/`，数据库只读；
2. 在生产库事务中执行迁移 dry-run 并回滚：会短暂取得 DDL 锁，但不保留结构；
3. 正式提交建表迁移：修改生产数据库结构；
4. 删除空结构：破坏性操作，只有确认 6 张表全部为空时才允许；
5. 历史回补：不属于阶段 B，必须按接口另行 dry-run、复核和授权。

不得用一次“继续”同时推定以上全部授权。每个数据库状态变化都要明确说明目标、备份、
验收和回滚方式。

## 3. 迁移前检查与备份

工作树必须干净：

```bash
git status --short
git log -1 --oneline
```

获得备份授权后执行：

```bash
source venv/bin/activate
python scripts/backup_before_limit_event_migration.py
```

工具会：

- 用 PostgreSQL 只读事务确认 6 张目标表均不存在；
- 生成全库 schema-only 自定义格式备份，不导出表数据；
- 用 `pg_restore --list` 验证目录可读；
- 保存数据库版本、Git、脚本哈希、备份哈希和 `database_rows_modified=0`；
- 将文件权限设为 `600`、目录权限设为 `700`。

输出目录格式：

```text
backups/before_limit_event_schema_YYYYMMDD_HHMMSS/
├── schema_before.dump
├── schema_before.dump.sha256
└── manifest.json
```

校验文件中的文件名是相对于备份目录的路径，应在该目录内执行：

```bash
cd backups/before_limit_event_schema_YYYYMMDD_HHMMSS
sha256sum -c schema_before.dump.sha256
pg_restore --list schema_before.dump
```

该备份只能恢复迁移前结构，不包含任何表数据。因为本次迁移是纯新增且不接触现有表，结构
备份足以支持阶段 B 回滚；进入阶段 C 写入历史数据前必须另做包含目标表数据的备份方案。

## 4. 事务 dry-run

获得 dry-run 授权后执行：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -v dry_run=1 \
  -f sql/migrations/008_create_limit_event_raw_schema.sql
```

成功标准：

- 没有同名目标表；
- 全部 DDL、约束、索引和注释可以创建；
- 末尾显示“dry_run 已启用”并执行 `ROLLBACK`；
- 运行后查询 `pg_catalog.pg_tables`，6 张目标表仍然不存在。

任一同名表存在时迁移会整体拒绝，不使用 `IF NOT EXISTS` 掩盖结构漂移。

## 5. 正式迁移与只读验收

只有 dry-run 和备份均通过并取得正式建表授权后，才执行：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -f sql/migrations/008_create_limit_event_raw_schema.sql
```

随后立即运行只读验收：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -v expect_empty=1 \
  -f sql/validate_limit_event_schema.sql
```

验收 SQL 强制使用 `BEGIN TRANSACTION READ ONLY`，并检查：

- 6 张表和关键字段全部存在；
- 约束全部已验证；
- 11 个显式查询/溯源索引全部存在；
- 来源字段与发布哈希没有异常；
- 回补前 6 张表总行数为 0。

执行记录必须追加到 `CHANGELOG.md`、`PROJECT_STATUS.md` 和
`docs/LIMIT_EVENT_DATA_ACQUISITION_DESIGN.md`，至少包含时间、Git 提交、备份目录、
迁移结果、验收结果和数据库是否写入业务数据。

## 6. 回滚

### 6.1 迁移事务失败

迁移文件在单一事务中执行；任一语句失败会整体回滚，无需手工删除半成品。

### 6.2 已提交但尚未回补

先只做回滚 dry-run：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -v confirm=DROP_EMPTY_LIMIT_EVENT_SCHEMA \
  -v dry_run=1 \
  -f sql/rollback/008_drop_empty_limit_event_raw_schema.sql
```

删除脚本会逐表确认零行；任一表非空立即失败。确需正式删除时，去掉 `-v dry_run=1`，但
这是破坏性数据库操作，必须重新取得明确授权。

### 6.3 已有回补数据

禁止使用空结构回滚脚本。先停止采集、对 6 张表和运行清单建立数据备份，明确保留/导出
范围，再编写独立迁移。不得用 `DROP ... CASCADE` 绕过外键与审计链。

## 7. 阶段 B 完成定义

只有以下条件同时满足，才能把阶段 B 标记为“已执行”：

- 结构备份与 SHA-256 验收通过；
- 迁移 dry-run 通过并确认未残留目标表；
- 正式迁移获得单独授权并提交；
- 只读验收确认 6 张表、约束和索引完整且全部为空；
- Git、变更记录、项目状态和数据字典同步；
- 尚未执行任何历史回补。

## 8. 执行记录

### 2026-07-29 迁移前结构备份

- Git：`e31639add313b0af431fac282a2f4845bc85daf5`，工作树干净；
- 目录：`backups/before_limit_event_schema_20260729_204524/`；
- 数据库：`stock_db` / PostgreSQL 16.14，备份时 public 表 19 张；
- 6 张目标表均不存在，数据库事务为只读，修改 0 行；
- `schema_before.dump` SHA-256：
  `6135541432bc2c1704188e6c34fe2a64a778efd0e54e53e41b1c808927891e03`；
- 目录权限 700，三个文件权限 600；`sha256sum -c` 与 `pg_restore --list` 均通过；
- 备份仅含结构，不含表数据；迁移 dry-run 和正式建表尚未执行。

### 2026-07-29 迁移事务 dry-run

- Git：`421459c`，工作树干净；
- 在 `stock_db` 中使用 `-v dry_run=1` 执行 `008`；
- 6 张表、11 个显式索引、约束和表注释全部成功创建；
- 文件末尾执行 `ROLLBACK`，没有提交结构变更；
- 运行后独立查询 `pg_catalog.pg_tables`，6 张目标表残留数量为 0；
- 正式建表与历史回补均未执行。

### 2026-07-29 正式迁移与空结构验收

- Git：`bdd6e0c`，迁移前备份和 dry-run 均已通过；
- `008` 在单一事务中成功提交，新增 6 张表和 11 个显式索引，不修改既有表；
- 随后独立执行 `validate_limit_event_schema.sql -v expect_empty=1`；
- 验收事务 `transaction_read_only=on`，缺失表/关键字段/索引均为 0；
- 43 项主键、唯一、外键和检查约束全部 `is_valid=true`；
- 6 张新表行数全部为 0，5 项来源/发布哈希异常检查全部为 0；
- 迁移后 4 项既有 PostgreSQL 只读集成测试全部通过，20260728 生产基线未受影响；
- 正式迁移只改变数据库结构，没有写入 Tushare 数据，阶段 C 历史回补尚未开始。
