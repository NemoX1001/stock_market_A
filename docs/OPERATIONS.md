# 运行手册

## 首次配置

```bash
cd /home/xin_1001/workspace/stock_data
cp .env.example .env
chmod 600 .env
```

编辑 `.env`：

```dotenv
TUSHARE_TOKEN=你的真实Token
STOCK_DB_URL=postgresql+psycopg2://用户名:密码@localhost:5432/stock_db
```

如果 Token 或密码曾硬编码在源码中，应在迁移后立即轮换。

## 每日手动运行

建议在交易日 16:00 后运行：

```bash
source venv/bin/activate
python -m pip install -r requirements.txt
bash entry_point.sh 20261027
```

将示例日期替换为目标交易日；补源及历史报告重建使用 `bash entry_point.sh YYYYMMDD --recover`。
`python run_daily.py [YYYYMMDD]` 也默认转入同一已提交版本的隔离入口，保留数据库及重试参数；
`--plan` 仅打印计划。隔离子进程核对父运行记录后才原地执行，避免重复转发。
旧 `--auto-commit-running-records` 不再用于手动隔离入口，须先显式审阅提交代码修复。
手工与定时运行默认都不改变 Git 历史。四源可忽略六个明确列出的运行记录 CSV，
但代码、配置或其他未提交改动仍会触发可复现性门禁，正式运行通过独立检出隔离草稿。
每次运行的审计信息写入
`reports/runs/daily_<T>_<run_id>.json`。

### 研究与生产执行隔离（2026-10-25）

Windows 现有任务 `Quant_Auto_Update` 仍调用同一个 `entry_point.sh`；
没有新增任务，原登录触发和 19:00 初报保留；晚间检查时段见下节。入口固定启动时的 HEAD，并用
`git show` 加载该版本的生产启动器，不导入工作区里未提交的 Python 文件。
只有已审阅并提交的修改才会进入生产执行；未提交研究草稿保持原样。
入口脚本自身若有未提交修改仍会拒绝启动，避免把启动保护也变成草稿例外。

生产启动器在 `backups/production_exec/<完整提交SHA>` 建独立本地检出，
不 fetch/push、不提交、不 reset、不自动清理。它只把 reports、backups、
三线 signals/plans 和 .env 连接回原目录；只在独立检出的 Git exclude 中
列出这些固定输出根，不修改主仓库忽略规则，不忽略任何代码/配置/测试。
六个运行 CSV 先备份、复制到执行检出；子流程 exit=0 或 2 时，只有原文件哈希
仍与启动前一致才回写。发现并发修改则拒绝回写，保留执行副本供人工处理。
报告直接写入原报告目录；部分失败仍须看日报质量门，不能仅凭文件存在判定成功。

涨停详情优先使用当天已审核发布的 `raw_limit_list_d` 真实时间、最终封板时间和开板次数；
真实时间可用时，未覆盖股票保留未知，不再为少量缺口等待分钟线服务；整日没有已发布
真实时间时才尝试 BaoStock。补源重建也先刷新涨停详情，
只读已发布源并更新衍生详情，不重新下载或覆盖 `daily_price`。

入口级锁覆盖准备、子进程及回写；子进程继承锁描述符。
run_daily 的日期/数据库锁通过 `STOCK_RUN_LOCK_DIR` 与原目录的手工任务共用。
不得并发手工运行未带锁的旧恢复入口；恢复时优先使用下述提交版入口。
日志仍为 `auto_run.log`，补充审计为 `reports/runs/committed_<id>.json`，
其中记录提交、检出目录、子进程退出码、账本备份与前后哈希。
exit=2 仍表示部分完成，不自动吞掉错误；不自动提交 CSV，也不覆盖研究代码。

```bash
# 只看计划，不建检出，不连接数据库/API
bash entry_point.sh 20261026 --plan

# 准备已提交检出并打印 run_daily --plan；不执行行情、报表或写库
bash entry_point.sh 20261026 --check

# 每日正式运行（定时任务默认用法）
bash entry_point.sh

# 历史日期仅补源、重建报告，不覆盖旧行情
bash entry_point.sh 20261023 --recover
```

第一次运行每个提交会复制本地 Git 对象（当前约 27 MB）；同提交复用。
执行检出、发布备份与审计路径互有关联，不自动删除；清理仍遵循下方保留规则。

### 晚到四源的有界自动补齐

部署记录（2026-10-25 23:19，上海时间）：经 UAC 管理员确认后，三个晚间触发器已安装，
现有任务共 5 个触发器。原登录/19:00 触发、动作、账号和设置均已逐项比对，保持不变。
此前的 `0x80070005 Access is denied` 安装阻塞已解除。安装结果及前后 XML 归档于
`backups/late_recovery_20261025_Qodu7H/admin_install_acd10ca0/`。
以下管理员命令保留供重新安装时使用，重复执行不会再添加同一时段；不是每日运行命令：

```powershell
$taskProject = '\\wsl$\Ubuntu\home\xin_1001\workspace\stock_data'
powershell -NoProfile -ExecutionPolicy Bypass -File "$taskProject\scripts\install_late_recovery_triggers.ps1" -BackupDirectory "$taskProject\backups\late_recovery_20261025_Qodu7H"
```

部署已核对 Windows 实际触发器列表；代码提交或 --plan 成功本身不能代替安装验收。

同一个 Windows 任务已安装每天 22:40、23:10、23:40 三个检查触发器，按上海时区。
无参数入口自动分流：22:40 前为原初报流程，22:40–23:45 只检查当天待补源，
23:45 后不再启动自动恢复。机器需在线；原任务不唤醒休眠，错过窗口不会扫描历史补写。

仅当天“已提交隔离入口”的最新关联记录满足以下条件时恢复（包括手动和定时初报）：

- 原任务为 partial，行情、连板、估值、基础报告四个核心步骤全部 success。
- 明确缺少四源中的至少一源，且没有 retryable=false 的代码保护等硬错误。
- 子记录与入口的日期、数据库、父运行 ID、提交 SHA 一致；损坏或缺失证据拒绝恢复。

手动 `--recover` 若只剩可重试的 kpl_list 缺口，也按既有方案 A 生成三线预览，
独立验收和工作簿质量门均通过后标记 `preview_validated`，运行仍为 partial/exit=2。
该关联记录可以交由当天晚间触发器继续补齐；缺少其他源、硬错误或未验收预览均不能
作为此类恢复起点。预览不冒充正式信号，补齐四源后重建正式版并停止后续重跑。

每个数据库/交易日/自然日晚间最多 3 次，间隔至少 20 分钟。只运行补源和报告重建，
不调用旧行情更新、不跨日扫描、不自动提交。每次最多 600 秒，超时终止独立进程组，
不只终止恢复外壳；失败账本不回写，已有发布备份及审计保留。
补齐后必须通过三线独立验收和工作簿质量门，且恢复记录为 validated，
后续检查才按 already_recovered 跳过。原初报的其他可选失败记录不会被改成成功。
缺源未消失可在下个时段重试；硬失败、超时、达到次数上限转人工，不无限重试。

手动查看自动判定（只读，不访问数据源）：

```bash
bash entry_point.sh --scheduled --plan
bash entry_point.sh --recover-pending --plan
```

恢复候选关联及尝试编号写入 committed 入口记录，子日报通过 parent_run_id 关联。
无待办/已补齐/等待间隔为无动作跳过；证据损坏、硬错误、次数耗尽保留非零状态。
不能仅凭最后一次 Windows 触发返回 0 判断整条初报成功，应查看原初报与恢复记录。
定时配置修改前的完整 XML 另存 backups/late_recovery_*，原设置、动作、账号不变。

`--database` 必须与 `STOCK_DB_URL` URL 中的数据库名一致；不一致时流水线会在首个
数据库写操作前拒绝启动，避免一次运行写入两个数据库。

成功标准：核心步骤均显示成功，最终生成当天 Excel。可选任务失败会在结尾单独列出。

## 预览交易历史

正式交易只保留完整口径信号。历史上曾由预览信号生成并经人工复核的记录不丢弃，分别
保存在 `m6/preview_trades_history.csv`、`s26/preview_trades_history.csv` 和
`s27/preview_trades_history.csv`。这些文件是只读历史证据，不参与正式成交数、收益或
门禁统计；日常回填不得把其中记录合并回 `trades.csv`。

M6 进度报告从 `20260817` 起，仅统计 `preview=0` 且符合冻结 v2
`main_l1_f4` 的正式记录：

```bash
python scripts/m6_progress_report.py
```

## 磁盘容量与保留策略

先只读盘点，不直接删除运行证据：

```bash
du -sh venv backups reports 2>/dev/null
find backups reports -type f | wc -l
```

`backups/` 与 `reports/` 可能包含发布、回滚和审计证据。删除前必须先确定保留期限、
确认目标绝对路径并生成待删清单；不要把 `venv/`、整个仓库或未审阅的通配结果作为
递归删除目标。虚拟环境可在确认依赖清单可重建后单独重建。

## 重跑单日

```bash
python run_daily.py 20260728
```

同一日期可重复运行；日增表和选股结果均按日期替换。

## 回溯区间

```bash
python run_backfill.py 20260701 20260728
```

回溯会逐个交易日执行完整流水线，耗时和 Tushare 积分消耗较高。旧文件 `run_backfill.py.txt` 不再作为正式入口。

## 单独运行

```bash
python scripts/update_today_all.py 20260728
python scripts/deep_fix_streak.py 20260728
python scripts/fetch_limit_details.py 20260728
python scripts/update_valuation.py 20260728
python scripts/export_report.py 20260728
python scripts/generate_ai_prompt.py 20260728
python scripts/update_fina.py 20260630
```

不要跳过 `deep_fix_streak.py` 后直接生成报告，否则连板梯队会不完整。

## 故障恢复

- API 返回空：不要手工清表；修复 Token、积分或网络后重跑同一日期。
- 核心步骤失败：后续报表不会执行；从 `run_daily.py 日期` 整体重跑最安全。
- PostgreSQL 无法连接：检查服务状态、端口、数据库名和 `.env` URL。
- 某日期策略结果错误：修复源数据后重跑该日期，旧策略记录会整体替换。
- 仅四源缺口：运行 `python scripts/recover_daily_sources.py YYYYMMDD --retries 4 --retry-delay 60`；四源未齐时不会误重建正式版。
- Excel 质量门失败：运行 `python scripts/validate_daily_artifacts.py --date YYYYMMDD` 查看缺文件、缺 sheet 或公式错误。

## 独立数据库恢复演练

恢复目标必须是全新的测试库，禁止将 `pg_restore` 指向生产库 `stock_db`。脚本只接受
`stock_db_restore_test_YYYYMMDD[_HHMMSS]` 格式的测试库名，目标已存在时会直接失败，
不会覆盖或清理任何数据库。

```bash
source venv/bin/activate
python scripts/restore_database_drill.py \
  backups/stock_db_before_integrity_20260728_180325.dump \
  --database stock_db_restore_test_20260728
```

流程会先检查备份目录，再新建测试库，以 `--no-owner --no-privileges` 恢复，最后在只读
事务中运行 `sql/verify_restore.sql`，检查全部表的精确行数、日期范围、约束、索引和已知
重复项。测试库默认保留供复核；删除测试库属于破坏性操作，必须单独确认后人工执行。

## 历史连板重算

仅在 `limit_times` 与官方 `up_limit` 出现系统性偏差时使用。先备份指定范围的原字段：

```bash
python scripts/backup_limit_streaks.py 20251101 20260728
```

确认压缩 CSV 和 SHA-256 文件存在后，再执行事务迁移：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -v start_date=20251101 -v end_date=20260728 \
  -f sql/migrations/005_rebuild_limit_streaks.sql
```

迁移以有效 `up_limit` 为最高优先级；仅在其缺失时沿用 `is_limit`。执行前输出预计变更量，
执行后强制断言 `limit_times >= 1` 与官方收盘封板口径一致，断言失败会回滚整个事务。
首次执行可额外传入 `-v dry_run=1`，完整运行后回滚，用于验证迁移 SQL。

## 已审计历史源数据缺口修复

此工具只面向审计确认的固定缺口，不是任意日期回补入口。先备份目标分区：

```bash
python scripts/backup_source_gap_partitions.py
```

默认仅从 Tushare 下载并校验，不写数据库：

```bash
python scripts/repair_source_gaps.py
```

确认所有分区的字段、日期、覆盖率和唯一键检查通过后，才显式写入：

```bash
python scripts/repair_source_gaps.py --apply
```

工具只允许目标分区当前为空时追加。所有远端数据在首个写操作前完成下载，正式写入位于
同一个事务中；任一分区已存在、数据量过低、字段不全、业务键重复或写后行数不符都会
终止并回滚。2026-07-28 的备份位于
`backups/source_gap_repair_20260728_214914/`。

## 历史策略只读对比

单日验证：

```bash
python scripts/backfill_strategy_picks.py 20260724
```

区间参数和输出解释见 `docs/STRATEGY_BACKFILL.md`。该工具当前只有只读 dry-run，不提供
写库参数。多日区间会一次性预加载主力控盘历史行情；单日运行不启用缓存，避免承担不
必要的一次性加载成本。

版本化发布前先备份原表，再执行迁移和发布工具：

```bash
python scripts/backup_strategy_picks.py 20260105 20260724
psql -h localhost -U postgres -d stock_db -W \
  -f sql/migrations/006_create_versioned_strategy_tables.sql
psql -h localhost -U postgres -d stock_db -W \
  -f sql/migrations/007_harden_versioned_strategy_constraints.sql
python scripts/publish_versioned_strategy_picks.py \
  reports/strategy_backfill_dry_run_20260105_20260724.json \
  backups/strategy_picks_20260105_20260724_时间戳/manifest.json
```

发布要求干净 Git、策略 SHA 与 dry-run 一致、备份哈希有效，并在写库前逐日复现
dry-run。结果只写 `strategy_picks_versioned`；原 `strategy_picks` 不覆盖。
`007` 将日期、数量勾稽、正价格以及 `(run_id,strategy_version)` 一致性下沉为数据库约束。

## 策略可成交回测

统一策略版本发布后，用只读工具按 D+1 开盘买入、D+2 收盘卖出评估：

```bash
python scripts/backtest_strategy_execution.py 20260105 20260724 \
  --top-n 1 --sleeves 2 --cost-bps 20
```

默认排除次日一字涨停和无法可靠处理公司行动的记录，使用两个轮换资金槽近似 T+1 资金
占用。`cost-bps` 是完整买卖的模拟成本，需要按实际券商费率调整。结果只写 `reports/`，
不会修改数据库。详细口径及限制见 `docs/STRATEGY_EXECUTION_BACKTEST.md`。

## 涨停事件数据源只读探针

在创建新表或历史回补前，用一个现有核心数据完整的交易日验证接口字段、题材分页、金额
单位和预计调用量：

```bash
python scripts/probe_limit_event_sources.py 20260728
```

工具显式使用 PostgreSQL 只读事务并只调用 Tushare 查询接口，不提供 `--apply` 参数。
结果写入 `reports/limit_event_source_probe_YYYYMMDD.csv/.json`；JSON 清单记录 Git、脚本
SHA-256、数据库只读状态、题材分页、单位检查、跨源差异和历史回补容量估算。任一必需字段
缺失、业务键重复、日期串分区、分页重叠、到达最大页数或单位检查失败都会终止，不执行
数据库写入。完整设计见 `docs/LIMIT_EVENT_DATA_ACQUISITION_DESIGN.md`。

## 涨停事件原始层迁移（已执行）

阶段 B 已于 2026-07-29 完成迁移、备份和只读空结构验收；该空状态是迁移时证据。当前
`raw_kpl_list` 已有历史数据，其余三张原始源表为空。以下命令保留作迁移过程参考，不要在
现有生产库重复执行 `008`。完整证据和回滚边界见
`docs/LIMIT_EVENT_SCHEMA_MIGRATION_RUNBOOK.md`。

迁移时使用的备份命令：

```bash
python scripts/backup_before_limit_event_migration.py
```

迁移时使用的事务 dry-run 命令：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -v dry_run=1 \
  -f sql/migrations/008_create_limit_event_raw_schema.sql
```

经单独授权后使用以下命令正式建表，并立即执行只读空结构验收：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -f sql/migrations/008_create_limit_event_raw_schema.sql
psql -h localhost -U postgres -d stock_db -W \
  -v expect_empty=1 \
  -f sql/validate_limit_event_schema.sql
```

`008` 执行时只新增 6 张空表，不修改任何现有表，也不执行历史回补。回滚 SQL 仅允许删除
全部为空的目标表；由于 `raw_kpl_list` 现已发布数据，该回滚 SQL 会按设计拒绝执行。

## `kpl_list` 历史 dry-run（全区间已完成并验收）

阶段 C 首个工具只下载和校验本地分区，没有 `--apply` 参数。单日 smoke 命令为：

```bash
python scripts/backfill_kpl_list_dry_run.py 20180102 20180102 \
  --request-budget 6 --max-trade-dates 1
```

冻结提交 `0a8da04` 的全区间运行已于 2026-07-31 完成并独立验收：2,078 个交易日、
578,056 行和同数唯一业务键；该 dry-run 完成时数据库只读、修改 0 行。运行目录、三会话
状态、续跑命令、失败处理和验收 SHA-256 见 `docs/KPL_LIST_BACKFILL_RUNBOOK.md`。
该本地目录是后续发布输入证据，不得手工编辑或直接导入；发布工具、目标分区备份、测试库
演练和生产写入均是后续独立权限边界。发布资产、隔离测试库命令、三重提交确认、独立验收
SQL 和按 `run_id` 回滚流程见 `docs/KPL_LIST_PUBLICATION_RUNBOOK.md`。2026-07-31 已在
`stock_db_kpl_publish_test_20260731` 完成发布 dry-run、正式发布、独立验收、回滚 dry-run
和正式回滚，最终测试库 6 张表恢复为空。随后生产发布 dry-run 完整回滚，正式发布
run_id `5120fe37-5036-4a86-af46-f1cd60dfeb48` 已提交并通过 11 项独立只读验收：
`raw_kpl_list=578056`、分区 2,078、运行记录 1。生产回滚未执行且仍需单独授权。

## `limit_list_d` 历史 dry-run 与隔离库发布演练

工具逐交易日完整请求 U/D/Z，只保存本地审计分区，不提供写库参数。提交资产后，单日
smoke 命令为：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20260728 20260728 \
  --request-budget 4 \
  --max-trade-dates 1
```

固定提交 `2a9087e` 的首次运行因真实时间格式超出假设而在落盘前失败；提交 `5ca0079`
的第二次运行观察到前导零被 Pandas 移除的 `93436`，同样在落盘前失败。两次运行均为
数据库修改 0 行，失败目录禁止续跑。校验现接受 5–6 位纯数字紧凑时间和 `HH:MM:SS`，
5 位值仅在校验副本中左补零，源文本不改写。再次重试仍需单独授权并使用新提交、新目录。
工具会在 PostgreSQL 只读事务中确认目标区间在 `raw_limit_list_d` 无既有行（增量
回填不要求全表为空），不会修改已经发布的 `raw_kpl_list`。完整字段、质量分级、续跑
和失败规则见
`docs/LIMIT_LIST_D_BACKFILL_RUNBOOK.md`。

发布链路自 2026-08-15 起支持每日增量：`prepare` 对无继承的 schema v5 运行按
`incremental` 模式生成计划，只允许追加到已发布最大 `trade_date` 之后；步骤见
`docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §5。

提交 `f5dea55` 的第三次运行完整发出交易日历和 U/D/Z 共 4 次请求，但源行混合有效与空
时间时触发 Pandas `int > None` 比较错误；分区落盘和数据库写入仍为 0。校验已改为先
筛选两端均非空的行再比较。三个失败目录均须保留。

固定提交 `222e99f` 的第四次运行已通过：130 行、130 个唯一业务键，U/D/Z 为 61/49/20，
130/130 行哈希独立复算一致。数据库只读且 `raw_limit_list_d=0`，既有
`raw_kpl_list=578056` 未变化。单日 smoke 已闭环；全历史 dry-run 仍需新的独立授权。

固定提交 `7bed822` 的首次全区间运行完成 95/1,615 日和 11,614 行后，在 20200421
因 2 行源端首次/最后封板时间倒序而失败。失败目录禁止续跑。schema v2 保留原始时间并在
分区、summary 和 manifest 中记录 `first_time_after_last_time_rows`；重新执行必须使用新
提交和新目录。先对 20200421 做单日回归 smoke，确认计数为 2 后再重跑全区间，两步均需
单独授权。

提交 `4e3a83d` 的首次 20200421 schema v2 smoke 得到 148 行并精确记录 2 行倒序时间，
但 D 类型自动重试使请求数为 5，超过授权上限 4，因此合规验收不通过。`ApiReader` 已改为
在每次真实尝试前执行硬预算检查，并同步用于探针和两个历史回补工具。修复提交后必须使用
新目录再次 smoke；旧目录只作缺陷证据。

固定提交 `8ec23c1` 的合规重跑已通过：请求 4/4、148 行、148 个唯一键、2 行倒序时间
原样计数，148/148 行哈希独立复算一致；数据库只读且 0 写入。下一步全区间重跑仍需新
授权，并必须使用新目录。

后续 schema v3 全区间运行已验真 1,552/1,615 日和 153,263 行，但在 20260427 的一条
零行情占位记录上安全失败。提交 `22aadaa` 的 schema v4 保留并计数 `last_time="0"`，
不将其解释为午夜。提交 `cd9bb98` 已在新目录完成以下 4/4 次、无重试真实回归：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20260427 20260427 \
  --request-budget 4 \
  --max-attempts 1 \
  --max-trade-dates 1
```

该回归取得 117 行、117 个唯一键，U/D/Z 为 65/34/18；零时间和零行情占位各 1，
117/117 行哈希、0700/0600 权限和数据库只读验收均通过。其后的 schema v4 全区间运行
虽完成 1,615 日、161,958 行，但漏标 3 条辅助字段为空的 U 类型占位，已禁止发布。

提交 `62228e6` 已按以下命令完成 20260428 真实回归：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20260428 20260428 \
  --request-budget 4 \
  --max-attempts 1 \
  --max-trade-dates 1
```

回归取得 103 行，U/D/Z 为 60/30/13；两条零时间/零行情占位均被正确计数，其中 U 类型
`603272.SH` 的 `limit_amount` 为空。全区间随后从 schema v4 完整运行继承 1,615 个分区；
`--seed-run` 与 `--resume` 互斥，会在复制前后执行完整哈希与质量验证，并在新侧车中记录
来源证明。旧运行目录不得原地修改、直接续跑或发布。完整证据、哈希和质量规则见
`docs/LIMIT_LIST_D_BACKFILL_RUNBOOK.md`。

提交 `30be30c` 的全区间继承已按上述门禁完成：1,615 日、161,958 行，实际仅使用 1 次
交易日历请求，没有重新抓取 U/D/Z；独立哈希、来源、质量、权限和数据库只读验收全部
通过。提交 `925365e` 随后已在专用隔离库完成结构部署、只读计划、空目标备份、发布
dry-run、正式写入 163,574 行、17 项独立只读验收、回滚 dry-run 和正式按 `run_id`
回滚；最终六表全空。生产计划随后绑定提交 `20a797c`，生产 dry-run 完整回滚，正式发布
提交 163,574 行并通过 17 项独立只读验收。当前生产 `raw_limit_list_d=161958`、分区
1,615、运行 1，`raw_kpl_list=578056` 未变化。执行证据、哈希和生产回滚门禁见
`docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md`。

## 四源 Git 分类检查（2026-10-25）

每日流程和恢复入口共用 `scripts/git_repro.py` 的
`four_sources_non_code_outputs_v1` 策略，覆盖四源 dry-run、prepare、backup、
publish。不是关闭 Git 校验，也不会自动提交、暂存或丢弃用户改动。

- 允许：六个 M6/A/BC1 运行 CSV；报告目录的明确非代码输出；策略卡与信号；
  日志；代码中逐项列出的 11 份已审阅研究 Markdown。
- 阻断：所有生产/研究脚本、SQL、配置、schema、依赖、测试及其他未分类文件。
  不按 `research_*` 名称放行，不允许环境变量把生产代码加入例外。
- 删除、重命名、冲突、符号链接、可执行输出仍需审阅，不能用移动文件绕过。
- 四源失败记录列出阻塞路径；此类错误不做 kpl 延迟数据重试，也不再泛称
  “约 22:30 后可重跑”。研究冻结验收仍用原有严格 Git 检查。

新 dry-run 的 `run.json`、`manifest.json`、每次续跑 session 和发布计划均留存
`git_dirty_scope` 与 `git_worktree`（真实 dirty 状态、放行路径及内容 SHA-256、
阻塞路径）。`git_dirty` 如实记录整个工作树状态：放行时仍可为 true，
只有分类证据完整、无阻塞路径时四源发布才接受；run/manifest 证据必须一致。
旧版干净工作树清单仍可验证；发布计划绑定的脚本哈希发生变化后，必须重新生成
计划和匹配备份，不复用旧计划绕过检查。数据缺口、目标分区、行数、事务及版本/
脚本哈希门禁均保留。放行运行 CSV 不等于其交易记录已经过业务审计。

此变更本身和仍在修改的代码也属于阻塞项，须审阅并提交/隔离后再补数。
允许报告文件变化不等于允许改变冻结输入：原有产物 SHA-256 验证仍执行。

## 测试

```bash
source venv/bin/activate
python -m unittest discover -s tests -v
```

单元测试不连接生产数据库，也不调用真实网络接口。恢复演练属于显式执行的 PostgreSQL
集成检查，不包含在默认单元测试中。

指定一个已完成的交易日，可显式运行只读 PostgreSQL 集成测试：

```bash
RUN_POSTGRES_INTEGRATION=1 STOCK_TEST_TRADE_DATE=20260728 \
  python -m unittest tests.test_postgres_integration -v
```

测试在只读事务中检查核心分区、业务键、策略价格和报表源聚合。也可以用 psql 输出人工
对账表：

```bash
psql -h localhost -U postgres -d stock_db -W \
  -v trade_date=20260728 -f sql/reconcile_report.sql
```
