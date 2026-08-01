# `limit_list_d` 历史回补 Dry-run 手册

状态：提交 `4a9c727` 的 schema v4 全区间运行已完成 1,615 个交易日、161,958 行，且
请求、哈希、业务键、权限、继承和数据库只读门禁均通过。但全量审计发现 3 条 U 类型
零行情占位因 `limit_amount` 为空而被旧规则漏标，schema v4 只计数 6/9 条，因此该运行
禁止发布。schema v5 已离线修复为“关键行情匹配、辅助字段逐项为 0 或空”，完整数据复算
得到时间倒序 6、零时间 9、零行情占位 9；1,615 分区、161,958 行的 v4→v5 临时继承
演练通过。提交 `62228e6` 的 20260428 schema v5 真实单日回归与提交 `30be30c` 的全区间
继承均已通过；完整 schema v5 资产可进入发布工具阶段，回补工具没有 `--apply`。

## 1. 范围与容量

| 项目 | 冻结值 |
|---|---|
| 接口 | `limit_list_d` |
| 实际最早非空日 | `20191128` |
| 官方文档历史起点 | `20200101` |
| 首轮截止日 | 执行时冻结的最近已完成交易日 |
| 分区 | 每个交易日完整请求 `U`、`D`、`Z` |
| 业务键 | `(trade_date, ts_code, limit)` |
| 单类型上限 | 未分片命中 2,500 行则丢弃并按 SH/SZ/BJ 重取；任一交易所分片命中仍拒绝 |
| 预计交易日 | 约 1,615 日，以交易日历为准 |
| 基础请求量 | 约 4,845 次，另加每个上限事件 3 次分片请求和有限重试 |
| 默认限速 | 每分钟 120 次 |
| 默认进程预算 | 9,000 次 |

容量估算使用 20260728 的 130 行样本，只用于安排时间和额度，不是历史完整性预期。按基础
请求量和每分钟 120 次估算，纯限速下界约 40 分钟；文件校验、重试和接口延迟另计。

## 2. 数据与时间质量

原始字段严格使用 `probe_limit_event_sources.py` 已验证的接口契约：

```text
trade_date, ts_code, industry, name, close, pct_chg, amount,
limit_amount, float_mv, total_mv, turnover_ratio, fd_amount,
first_time, last_time, open_times, up_stat, limit_times, limit
```

金额和市值保留 Tushare 的元口径，不在 dry-run 中换算。历史可得时刻无法证明，因此所有
分区固定使用：

```text
availability_quality = unknown
available_at = NULL（发布阶段）
```

历史范围质量按日期区分：

- `20191128–20191231`：`pre_documented_history`；
- `20200101` 起：`documented_history`。

这只描述数据位于官方文档范围内还是范围外，不代表当时盘中真实可得。历史记录仍只允许
用于收盘后研究。

[Tushare 官方字段契约](https://tushare.pro/document/2?doc_id=298)把 `first_time` 定义为
首次封板时间、`last_time` 定义为最后封板时间，但历史源数据存在顺序倒置。工具不得交换
或改写字段；schema v2 在分区侧车、`summary.csv` 和 `manifest.json` 中记录
`first_time_after_last_time_rows`，供发布和研究层降级处理。

20260427 起还观察到官方文档未定义的封板时间 `"0"`。这些记录满足 `close=0`、
`pct_chg=-100`，且 `amount/limit_amount/float_mv/total_mv/turnover_ratio/fd_amount` 逐项为
零或空。schema v5 不把 `"0"` 解释为 `00:00:00`，也不删除或改写源记录，而是分别记录：

- `zero_time_sentinel_rows`：任一封板时间原值为 `"0"` 的行数；
- `zero_market_placeholder_rows`：`close=0`、`pct_chg=-100`，且上述六个辅助字段逐项为
  0 或空的行数；任一辅助字段非零均不计入。

原始层保留源值与行哈希；研究层必须排除 `zero_market_placeholder`，时间类研究对
`zero_time_sentinel` 按缺失值处理。其他不支持的时间文本仍然硬失败。

## 3. 工具边界

入口：

```text
scripts/backfill_limit_list_d_dry_run.py
```

工具会：

- 通过 Tushare 交易日历枚举区间内开市日；
- 每日分别请求 `U`（涨停）、`D`（跌停）、`Z`（炸板）；
- 显式冻结字段、2,500 行上限、交易所回退策略和请求参数哈希；
- 未分片类型命中上限时丢弃该响应，按 SH/SZ/BJ 重取；校验每个分片未再次命中上限、
  日期/类型/代码后缀一致、跨分片业务键互斥，且合并行数不少于被丢弃的响应；
- 校验返回日期、类型、业务键、非负数、整数计数字段和封板时间格式；
- 对首次封板晚于最后封板的源记录保留原值并显式计数，不交换字段；
- 对时间值 `"0"` 和零行情占位记录保留原值并分别计数，不解释成午夜；
- 允许某一种类型为空，但拒绝一个交易日三种类型全部为空；
- 将三类数据合并为一个确定性 gzip 分区，并保存 JSON 审计侧车；
- 逐行生成可从持久化 CSV 复算的 `source_row_hash`；
- 在每次续跑前重新校验请求参数、文件、逐行哈希、类型计数和质量标记；
- 冻结 Git 提交、当前脚本、探针脚本和运行时脚本 SHA-256；
- 使用 PostgreSQL 只读事务确认 `raw_limit_list_d` 仍为空。
- 仅在显式传入 `--seed-run` 时从 schema v4 完整运行继承到 schema v5；继承前后均重验
  运行配置、权限、清单、摘要、文件哈希、逐行哈希、业务键、请求勾稽和源质量计数。

工具不会：

- 写 `raw_limit_list_d`、运行台账或其他数据库表；
- 修改已经发布的 `raw_kpl_list`；
- 自动接受 U/D/Z 全空的交易日；
- 覆盖已有分区或忽略 `.partial` 文件；
- 提供 `--apply` 或生产发布入口。

## 4. 输出资产

默认目录：

```text
reports/limit_list_d_backfill_dry_run_起始日_结束日_GIT提交/
├── run.json
├── manifest.json
├── summary.csv
└── partitions/
    ├── YYYYMMDD.csv.gz
    └── YYYYMMDD.json
```

目录权限为 0700，文件权限为 0600。每个侧车记录：

- 精确请求参数及 SHA-256；
- gzip 文件 SHA-256；
- 总行数、唯一键数、U/D/Z 分项行数；
- 请求数、每类型实际抓取模式、初始/交易所分片行数及请求数、抓取时间、历史质量和源端
  时间顺序异常、零时间哨兵和零行情占位计数；
- 数据库修改 0 行。

`manifest.json` 汇总已完成/剩余交易日、下一日期、会话状态、请求数、行数、三项源质量
计数、继承分区/行数、依赖哈希和 `summary.csv` SHA-256。继承侧车还冻结来源 run_id、
schema、Git 提交、来源清单/侧车/gzip SHA-256；继承本身不计入当前会话请求数。

## 5. 单日真实 smoke

只有在代码、测试和文档提交后才能运行，因为工具拒绝脏工作树。前三次执行均被质量门禁
安全拦截，第四次执行通过：

- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20260728_20260728_2a9087e5b154/`；
- run_id：`7e2f3206-2991-4457-804d-3d74bc35edfb`；
- `manifest.json` SHA-256：
  `407e804213e6a0bf1ab314a4fe75392641b3d2a252ddd24631b43a323ffeca45`；
- `run.json` SHA-256：
  `724f6221ece07097888549397036163e1ccb48df3d237c010aa2df6a654cb4d5`；
- 实际请求：交易日历 1 次、U 分区 1 次；
- 结果：源端 `first_time` 不是工具假设的纯 `HHMMSS`，在分区落盘前失败；
- 数据库：只读事务，`raw_limit_list_d=0`，修改 0 行；
- 处置：失败目录保留，禁止续跑；提交 `5ca0079` 兼容 6 位 `HHMMSS` 和
  `HH:MM:SS` 后使用新目录重试。

第二次执行记录：

- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20260728_20260728_5ca0079ddde6/`；
- run_id：`db184ed4-0419-4ac8-84ff-03073392f028`；
- `manifest.json` SHA-256：
  `40b02dd6f4473fd4da6d99b130d93bef37a24b9193b4a514b936c2dffb3696fc`；
- `run.json` SHA-256：
  `14fd783e6c4c529eca3f3a393b770e2ae19ac3b062460bc08a3dec51e7ccd239`；
- 实际请求：交易日历 1 次、U 分区 1 次；
- 结果：Pandas 推断源列后把前导零移除，实际观察值为 `93436`，应仅在校验与排序时解释为
  `09:34:36`；仍在分区落盘前失败；
- 数据库：只读事务，`raw_limit_list_d=0`，修改 0 行；
- 处置：第二个失败目录同样保留且禁止续跑；解析器收窄扩展为接受 5–6 位纯数字紧凑时间，
  5 位值只在校验副本中左补零，持久化文本和源行哈希继续保留源端原值。

第三次执行记录：

- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20260728_20260728_f5dea55b9e0c/`；
- run_id：`e390729b-bd27-49b2-97a7-59b0f9821dfd`；
- `manifest.json` SHA-256：
  `da27256214f08d14893584dbe412ad2e3486b2af6810caebc578b15563478421`；
- `run.json` SHA-256：
  `13cac4c02ab1a79954298e7b31431d25424cc1e8c26aa9f3aa235eb47fdf1e3a`；
- 实际请求：交易日历和 U/D/Z 共 4 次，未超出授权预算；
- 结果：源行同时包含有效时间与空时间时，Pandas 在布尔掩码生效前比较 `int > None`，
  触发 `TypeError`；仍在分区落盘前失败；
- 数据库：运行清单和独立核验均确认只读事务，`raw_limit_list_d=0`、修改 0 行；既有
  `raw_kpl_list=578056` 未变化；
- 处置：第三个失败目录保留且禁止续跑；先筛选首次和最后时间均非空的行，再执行先后比较，
  并新增混合空值回归样本。

第四次执行及独立验收记录：

- 固定提交：`222e99fe0ba11e3a004b55630d30eb4d0947ed0a`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20260728_20260728_222e99fe0ba1/`；
- run_id：`6e5dcb8a-c19b-499f-b52a-623d9837800d`；
- `manifest.json` SHA-256：
  `b57512962e4af3a53d53441645c6f724f5e97c83d79df6783498dbafa1387964`；
- `run.json` SHA-256：
  `1e9f426be7632ca39cc07e65d20d3e1a0073d2dd030b656e3e870691373724dd`；
- `summary.csv` SHA-256：
  `4b925eda9c4ccf78abd1e4cb924faaf9c39d2d70f2eb1ad0edcd208bc44f6ce7`；
- `20260728.csv.gz` SHA-256：
  `a06ab887535c9fee8a3c7c8950d40047fd695372c4936e3aab4af8277e02697e`；
- 实际请求：交易日历和 U/D/Z 共 4 次，状态 `complete`；
- 数据：130 行、130 个唯一业务键、重复 0；U/D/Z 分别为 61/49/20 行；
- 独立复算：130/130 个源行哈希一致，gzip/侧车和 summary/manifest 哈希一致；
- 时间形态：53 个五位首次时间、49 个空首次时间、20 个空末次时间，均通过校验且保留
  源端文本；
- 数据库：独立只读核验 `transaction_read_only=on`、`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行。

schema v2 的 20200421 回归 smoke 记录：

- 固定提交：`4e3a83d8c19d6d76e2eecab5af8b3df1a19377cc`；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20200421_20200421_4e3a83d8c19d/`；
- run_id：`699720e5-ee28-4c23-9ad5-a9f4fc6df752`；
- 数据结果：148 行、148 个唯一键、重复 0；U/D/Z 为 59/4/85；
- 源质量：`first_time_after_last_time_rows=2`，两行原始时间和 148/148 个行哈希均被
  独立复算确认；
- 文件结果：gzip/侧车和 summary/manifest 哈希一致；`manifest.json` SHA-256 为
  `6b28451f9fc3220babbd39311bf5084f3585a0c46ed19c8626bbf4fe0eb6fee9`；
- 授权合规：**不通过**。D 类型首次请求失败后自动重试，实际请求 5 次，超过明确授权的
  4 次上限 1 次；manifest 虽为 `complete`，该目录只能作为数据与缺陷证据，不能作为正式
  合规 smoke；
- 数据库：独立核验只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行；
- 处置：请求预算下沉到 `ApiReader` 每次真实尝试之前检查，达到上限时不再发出请求；同一
  硬上限同步用于数据源探针、`kpl_list` 和 `limit_list_d` 回补工具。修复后使用新提交、
  新目录重新 smoke。

硬预算修复后的合规回归记录：

- 固定提交：`8ec23c149438db35b3f0541cf0b070531d65ebf7`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20200421_20200421_8ec23c149438/`；
- run_id：`9bb4d5fe-604d-4db0-965c-549d5a6b8742`；
- 状态：`complete`，实际请求 4 次/授权硬上限 4 次；
- 数据：148 行、148 个唯一键、重复 0；U/D/Z 为 59/4/85；
- 源质量：`first_time_after_last_time_rows=2`，两条原始时间保持不变；
- 独立验收：148/148 行哈希可复算，gzip/侧车和 summary/manifest 哈希一致；
- `manifest.json` SHA-256：
  `9723ecca5fefb874ada084f7967a53c5b79c2a146c77cc71ac0588c550d485e3`；
- `run.json` SHA-256：
  `02b8e31ad493f18d7e58562ec64304a70272a0ef43784b6bd0b5fc3efddf3de9`；
- 数据库：独立核验 `transaction_read_only=on`、`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行；
- 审计结论：数据质量和授权合规双通过，可以进入全区间重新执行的权限评审。

schema v4 的下一次单日回归 smoke 命令如下；必须使用提交 `22aadaa` 之后的文档提交和
新目录：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20260427 20260427 \
  --request-budget 4 \
  --max-attempts 1 \
  --max-trade-dates 1
```

预计调用一次交易日历和三次 `limit_list_d`。smoke 的通过条件：

1. `manifest.status=complete`；
2. 交易日、分区和 U/D/Z 请求均完整；
3. 业务键重复、类型串分区和上限命中均为 0；质量计数必须精确为
   `zero_time_sentinel_rows=1`、`zero_market_placeholder_rows=1`；
4. 每个源行哈希均可从 gzip 中复算；
5. `raw_limit_list_d` 查询事务为只读且保持 0 行；
6. 工作树、脚本和依赖哈希与 `run.json` 一致。

所有旧 smoke 和失败目录均作为证据保留，不得用新代码直接续跑旧清单。schema v4 的
20260427 真实回归已按上述条件通过，完整哈希见本手册后文执行记录。

## 6. 全区间执行

单日 smoke 独立验收通过后，冻结最近已完成交易日并创建新目录。若不继承旧资产，可从头
执行：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20191128 截止日 \
  --request-budget 9000
```

schema v5 真实回归通过后，使用已验收的 schema v4 完整运行作为安全继承来源：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20191128 20260728 \
  --seed-run reports/limit_list_d_backfill_dry_run_20191128_20260728_4a9c727e6663 \
  --request-budget 4 \
  --max-attempts 1
```

`--seed-run` 只用于创建新目录，与 `--resume` 互斥。它会重验并复制全部 1,615 个分区，
运行配置和每个新侧车都保留来源证明；因为目标日期已完整，不会重新请求分区数据。任何
来源状态、覆盖范围、哈希、权限或 schema v4 旧质量计数失败都会在继承前终止。

默认预算足以覆盖从头运行约 4,845 次基础请求，但账户当天可能还有其他 API 消耗。进程预算不
代表账户全局剩余额度。schema v2 后的进程预算是包含失败重试在内的硬上限；达到上限前
无法完成当前分区时安全失败且不落盘。若在完整分区边界因预算结束为 `partial`，使用相同
提交和参数续跑：

```bash
python scripts/backfill_limit_list_d_dry_run.py 20191128 截止日 \
  --resume reports/limit_list_d_backfill_dry_run_20191128_截止日_GIT提交 \
  --request-budget 9000
```

首次全区间执行记录：

- 固定提交：`7bed822a6d4a55adf90d8fa0ef14a7ed5022736d`；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20191128_20260728_7bed822a6d4a/`；
- run_id：`2047f5b0-86e9-48e0-b190-be4bfa683597`；
- 完成范围：95/1,615 个交易日，`20191128–20200420`；
- 已保存：11,614 行、11,614 个唯一业务键；累计 288 次清单内请求，其中包含一次成功
  重试和失败日 U 类型请求；
- 失败点：`20200421` U 类型，`first_time > last_time`；
- `manifest.json` SHA-256：
  `579018246c1956d6fe718355c39a7a2a1b35082d7a906dd934cdd5f9a09b0705`；
- `run.json` SHA-256：
  `c94af5c733f4800ef59edabcbef57d7c9b19ea4f82508d5bc65166ff46c61f96`；
- `summary.csv` SHA-256：
  `2a042c15e62c9b024f0a22df84e77645ed9c80ee3c66d1d61eece723d3d88300`；
- 定向诊断另调用 20200421 U 类型一次：59 行中有 2 行倒序，省广集团原值
  `153103/131709`，梅轮电梯原值 `143539/131138`；不交换、不修正；
- 数据库：运行清单和独立核验均确认只读，`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行；
- 处置：失败目录和 95 个已完成分区保留为 schema v1 证据，但新代码不得续跑旧清单；
  schema v2 先使用新提交和新目录对 20200421 做单日回归 smoke，确认异常计数为 2 后再
  重新执行全区间。

第二次全区间执行记录：

- 固定提交：`1d83d9443139eafd7d62172a728dfa5028083d3d`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20191128_20260728_1d83d9443139/`；
- run_id：`348b9e14-1801-43ae-b854-4bdee6444af5`；
- 完成范围：1,296/1,615 个交易日，`20191128–20250403`；剩余 319 日，下一日
  `20250407`；
- 已保存：125,764 行、125,764 个唯一业务键、1,296 个 gzip 分区及同数侧车；
- 实际请求：3,918/9,000 次，硬预算未超限；其中完整分区请求 3,915 次；
- 源质量：累计 `first_time_after_last_time_rows=6`，均保留原值；
- 失败点：`20250407` D 类型恰好返回 2,500 行，无法证明没有截断，故在该日落盘前
  按门禁失败；官方契约允许按 `exchange=SH/SZ/BJ` 进一步拆分；
- `manifest.json` SHA-256：
  `48c4f38905a2a99a17ade83751a666707e99670e9f698590629d107bdb719681`；
- `run.json` SHA-256：
  `d40b16999e1dabdcf38b345a8d7d46745d7926262c9ea45b2637895c93859006`；
- `summary.csv` SHA-256：
  `9dd72d7afb71f64521ffeaa1cff1b7a33a015a8158cc46d27173298ef6970424`；
- 数据库：运行清单和独立核验均确认只读，`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行；
- 处置：失败目录和已完成分区保留，不自动续跑、不放宽 2,500 行门禁。先在现有请求授权
  之外单独批准 20250407 D 类型的 SH/SZ/BJ 三次诊断；若分片结果完整且互斥，再修改工具、
  增加离线测试，并使用新提交和新目录重跑，禁止用新代码续跑该失败清单。

20250407 D 类型交易所分片诊断：

- 固定提交：`da7bc4ff96940c4c5ec18afa8c7918927259b133`，工作树干净；
- 诊断目录：
  `reports/limit_list_d_exchange_diagnosis_20250407_D_da7bc4ff9694/`；
- 授权与实际请求：SH/SZ/BJ 各一次，3/3 次，`max_attempts=1`，没有重试；
- 分片结果：SH 1,210 行、SZ 1,594 行、BJ 0 行，合计 2,804 行；各非空分片均低于
  2,500 行上限，日期均为 20250407、类型均为 D、代码后缀与交易所完全匹配；
- 完整性：2,804 个唯一业务键、跨交易所重复 0；独立复算 2,804/2,804 个源行哈希一致，
  `first_time_after_last_time_rows=0`；
- `manifest.json` SHA-256：
  `024640d99178d3bd350787b7f991922c2e4076ef62a683496f20c4fd62b0b9e2`；
- 数据库：诊断脚本完全不连接数据库，修改 0 行；之前失败运行的独立只读核验结果不变；
- 结论：未分片返回的 2,500 行确实被接口上限截断。实现应在单类型首次查询命中上限时
  丢弃该不完整响应，改为 SH/SZ/BJ 三分片重新请求；每个分片继续执行 2,500 行硬门禁、
  日期/类型/代码后缀、跨分片业务键互斥和总行数校验。不得直接接受首个 2,500 行结果。

schema v3 交易所分片实现：

- 固定提交：`8521e8b3db8275c3415ed73d82468e85a94ba3a1`；脚本 SHA-256：
  `dea7e463dfdabb051510a2b71e406681a2058960ad43dce8b99ca8cb67195116`；
- 未分片请求低于 2,500 行时行为不变；命中上限时丢弃不完整响应，并依次请求
  SH/SZ/BJ，三个分片全部成功且通过门禁后才合并；
- 新增 `fetch_details` 侧车契约，冻结每类型 `single/exchange_fallback` 模式、初始与分片
  行数、实际请求次数；续跑会用持久化 CSV 重新核对交易所计数和请求勾稽；
- schema 升级为 v3，所有 schema v1/v2 目录均不得由新代码续跑；
- 离线回归共 72 项：68 项通过，4 项 PostgreSQL 集成测试按设计跳过；覆盖不完整响应
  丢弃、交易所分片合并、分片再次触顶、错误代码后缀、总行数不足、侧车篡改及旧 schema
  拒绝；
- 下一真实回归应在新目录执行 20250407 单日 smoke，固定 `--max-attempts 1`，预计且硬性
  限制为 7 次请求：交易日历 1、U 1、D 初始 1、D 的 SH/SZ/BJ 3、Z 1。

schema v3 首次真实 smoke：

- 固定提交：`41e7daf384753da2a0e32f43e60c9f531285e186`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20250407_20250407_41e7daf38475/`；
- run_id：`24d87cf8-e2ba-4c7d-8bfa-2cbfeeb1990a`；状态 `complete`；
- 授权与实际请求：7/7 次，`max_attempts=1`，没有重试；交易日历 1 次、完整分区 6 次；
- 数据：2,836 行、2,836 个唯一业务键、重复 0；U/D/Z 为 24/2,804/8；D 类型使用
  `exchange_fallback`，SH/SZ/BJ 为 1,210/1,594/0；
- 独立复算：2,836/2,836 个源行哈希一致，schema v3 抓取详情、日期、类型、交易所计数、
  请求勾稽和时间质量全部通过；`first_time_after_last_time_rows=0`；
- `manifest.json` SHA-256：
  `c3b45bc893c88fc2491f1c61cd79ca7f3ef5acb588ad75f293171adfd579855b`；
- `run.json` SHA-256：
  `109c4f4bb6b0743348870d3bd84908f5030ebd3cabf0ae3b4b413505d4181231`；
- `summary.csv` SHA-256：
  `8b973af34644421e6249ab7653c09a430fd8ed4d0142307410f539cd7feb2914`；
- 分区 gzip/侧车 SHA-256：`2cd10866c44cbe9f4e513aad1898ceec272abc1fed1ed3e3ef0fdce935ae5924` /
  `408206780bbebeecc039a3deeef0c5b988b2f2f0a2a302abfd7cad55726039fa`；
- 数据库：独立只读核验 `transaction_read_only=on`、`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行；
- **整体合规不通过**：根目录为 0700、文件为 0600，但 `partitions/` 子目录由默认 umask
  创建为 0755，不符合本手册的目录 0700 契约；该目录保持原状作为失败证据，不得发布；
- 修复提交：`d1e29b51a232ff17144a65a22d2e772d85ff7154`，脚本 SHA-256
  `c307e897718b32327cfda1bcbff36b435a86f9d6a68e4968fde4a37db0bc468a`；创建分区目录后
  强制 0700，续跑时发现权限漂移立即拒绝。72 项离线回归仍为 68 通过、4 按设计跳过。

schema v3 合规重跑及独立验收：

- 固定提交：`52c75c3714a3f78f2834cb7f916b6395934d86b5`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20250407_20250407_52c75c3714a3/`；
- run_id：`f530e7ed-4812-44b0-abce-d8d7b67eaf8c`；状态 `complete`；
- 授权与实际请求：7/7 次，`max_attempts=1`，没有重试；交易日历 1 次、完整分区 6 次；
- 数据：2,836 行、2,836 个唯一业务键、重复 0；U/D/Z 为 24/2,804/8；D 类型使用
  `exchange_fallback`，SH/SZ/BJ 为 1,210/1,594/0；
- 独立复算：2,836/2,836 个源行哈希一致，schema v3 抓取详情、日期、类型、交易所计数、
  请求勾稽和时间质量全部通过；`first_time_after_last_time_rows=0`；
- 权限：运行根目录和 `partitions/` 均为 0700，`run.json`、manifest、summary、gzip 和
  分区侧车全部为 0600；
- `manifest.json` SHA-256：
  `e3a3185fa3ed523dd3cbe45fd7c96b4bd6b4584126c8cb7a6ec1d2e9c2d4eca4`；
- `run.json` SHA-256：
  `434e2fe15d2a04ec259c3ab58bf5fc39950c9977d4b24a8dd22e722e8a17e2dc`；
- `summary.csv` SHA-256：
  `8b973af34644421e6249ab7653c09a430fd8ed4d0142307410f539cd7feb2914`；
- 分区 gzip/侧车 SHA-256：`2cd10866c44cbe9f4e513aad1898ceec272abc1fed1ed3e3ef0fdce935ae5924` /
  `df0f5147df12ab17575dca07b8477637ca79fe36acfe35e9362b5ec5ff04a5c7`；
- 数据库：独立只读核验 `transaction_read_only=on`、`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行；
- 审计结论：数据质量、请求授权、数据库边界和资产权限全部通过，可以进入 schema v3
  全区间新目录 dry-run 的权限评审。所有旧 schema 和失败 smoke 目录继续只作证据保留。

schema v3 全区间运行及 20260427 安全失败：

- 固定提交：`4a71dbfe6ba454dda622860ac690a3a92898b968`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20191128_20260728_4a71dbfe6ba4/`；
- run_id：`4e16f3ec-e217-49e2-9226-3ccc648e593f`；状态 `failed`；
- 完成范围：1,552/1,615 个交易日，`20191128–20260424`；剩余 63 日，下一日
  `20260427`；
- 已保存：153,263 行、153,263 个唯一业务键、1,552 个 gzip 分区及同数侧车；
- 实际请求：4,700/9,000 次，其中已落盘分区对应 4,697 次；20250407 D 类型按 schema
  v3 正确使用 SH/SZ/BJ 回退并取得 1,210/1,594/0 行；
- 源质量：累计 `first_time_after_last_time_rows=6`；已完成 153,263 行中，零时间哨兵、
  非正收盘价、`pct_chg=-100` 和零行情字段组合均为 0；
- 失败点：20260427 D 类型返回一条 `last_time="0"`，旧 schema v3 不能证明其语义，故在
  当日落盘前失败；
- `manifest.json` SHA-256：
  `f034d7d1ea1c3662647ba4f7c8edf5a90abd6fc748c293dc43542086397f55df`；
- `summary.csv` SHA-256：
  `31befe274aaeabe8cbc042db396be7cc233f479fbb10364ac5ae48890ffd5ca6`；
- 独立验收：1,552 个分区、153,263 行、153,263 个唯一键、4,697 个分区请求和 6 条
  时间倒序均与清单一致；根目录/分区目录 0700、文件 0600；
- 数据库：独立只读核验 `transaction_read_only=on`、`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行。

20260427 U/D/Z 定向时间诊断：

- 诊断目录：`reports/limit_list_d_time_diagnosis_20260427_UDZ_4a71dbfe6ba4/`；
- 授权与实际请求：U/D/Z 各一次，3/3 次，`max_attempts=1`，没有重试；
- 结果：U 65 行、D 34 行、Z 18 行，全部日期/类型一致且业务键唯一；U/Z 不存在非法
  时间；D 仅 `603959.SH` 的 `last_time="0"`；
- 异常行原值：`close=0`、`pct_chg=-100`、`amount/limit_amount/float_mv/total_mv/`
  `turnover_ratio/fd_amount=0`、`first_time` 为空、`last_time="0"`；
- 诊断脚本 SHA-256：
  `004daae56d08f4491df0e19d5a624859628bb62e7cf8fe8d3dc83141ad0b526c`；
- `manifest.json` SHA-256：
  `df84e7e375a69587f9db362322886563bca2b4007f3c3e171c2e322c98807920`；
- U/D/Z gzip SHA-256：
  `73280a22e654d5e9befebe8ff5c4bb2441031a54586479ce351911e43e887055` /
  `d2c2c748bbed2b392978ca177b96954329abdd7c2385a45837ed7ba43edba1a0` /
  `f73c4c14bbd6fa9d074a001eff8ae7e58612f96bf99fd6acb691ad3cb770bd60`；
- 数据库：诊断脚本不连接数据库，修改 0 行。

schema v4 占位质量与安全继承实现：

- 固定提交：`22aadaa22396ff19933307439f4f8e3e9036b632`；脚本 SHA-256：
  `79514459d7f20c55f2587144a90228269e910c37103f3eed19ef809ec29c8c98`；
- `"0"` 仅在时间比较副本中作为缺失值，持久化文本和 `source_row_hash` 原样保留；新增
  `zero_time_sentinel_rows` 与 `zero_market_placeholder_rows` 两项分区/汇总/运行计数；
- 新增 `--seed-run`：只接受 schema v3、零数据库写入、与目标日期范围一致的连续前缀；
  来源根目录/分区目录必须 0700，文件必须 0600；清单、摘要、请求参数、gzip、行哈希、
  业务键、类型、分片请求和旧质量计数必须全部通过；
- 继承到新目录时 gzip 字节不变，新侧车升级为 schema v4 质量计数并记录来源 run_id、
  schema、提交和来源清单/侧车/gzip 哈希；复制后再次执行完整分区验证；
- 真实失败资产的离线演练成功继承并复核 1,552 个分区、153,263 行；来源清单哈希为
  `f034d7d1...f55df`，没有调用 Tushare 或数据库；临时演练目录已删除；
- 全套离线回归 73 项：69 项通过，4 项 PostgreSQL 集成测试按设计跳过。

schema v4 20260427 单日真实回归及独立验收：

- 固定提交：`cd9bb987584860c9d6bc514c70a70a750904f85e`，工作树干净；
- 运行目录：
  `reports/limit_list_d_backfill_dry_run_20260427_20260427_cd9bb9875848/`；
- run_id：`634281de-1c74-4209-840d-057250c7385f`；状态 `complete`；
- 授权与实际请求：4/4 次，`max_attempts=1`，没有重试；交易日历 1 次、U/D/Z 各 1 次；
- 数据：117 行、117 个唯一业务键、重复 0；U/D/Z 为 65/34/18，三类均为 `single`；
- 源质量：`first_time_after_last_time_rows=0`、`zero_time_sentinel_rows=1`、
  `zero_market_placeholder_rows=1`；唯一占位行为 D 类型 `603959.SH`，持久化
  `last_time="0"`；
- 独立复算：117/117 个 `source_row_hash` 一致，业务键、类型、请求参数、请求勾稽和
  schema v4 质量计数全部通过；
- 权限：运行根目录和 `partitions/` 均为 0700；run、manifest、summary、gzip 和侧车均为
  0600；
- `run.json` SHA-256：
  `884f7c4dc31b501a5826e76269d17cc6011cdfa954feeec517ae0f961cbcfd4d`；
- `manifest.json` SHA-256：
  `1f3bc551ac4d038421fe869267e1e10eb55ae91eaca2a6d3ede10e4ad2f1a51b`；
- `summary.csv` SHA-256：
  `b3cbac6ed1e78ef9f15cd1939e0b2648f32875692e98bdb9c34c1b6f3dae7a15`；
- 分区 gzip/侧车 SHA-256：
  `104243bc9bae5fac4d4ecc11e552e4a3a0311ac9c6a0c10d26b547b46b23a21c` /
  `0a60eefaf53d3306669aadd8e03e42d8808c4b4fb4c24e136c54a594d0721d54`；
- 数据库：运行清单和独立核验均为只读，`transaction_read_only=on`、
  `raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行；
- 审计结论：schema v4 对真实零行情占位的原值保留、计数、哈希、授权、权限和数据库边界
  均已闭环，可进入 `--seed-run` 继承与剩余 63 日采集的权限评审。

schema v4 全区间运行、独立验收与审计否决：

- 固定提交：`4a9c727e6663fa3c628d215470234ed657ed36ce`；运行目录：
  `reports/limit_list_d_backfill_dry_run_20191128_20260728_4a9c727e6663/`；run_id：
  `a4aed7f5-756c-453b-b005-6a3c590438a0`；
- 继承来源为 schema v3 失败运行 `4e16f3ec-e217-49e2-9226-3ccc648e593f`：全量复核并继承
  1,552 个分区、153,263 行；新增抓取 63 日、8,695 行；最终 1,615/1,615 日、
  161,958 行和同数唯一业务键；
- 当前进程请求 190/300 次，交易日历 1 次、U/D/Z 189 次，无重试；累计分区采集请求为
  4,886 次（继承 4,697 次、新增 189 次）；
- 独立验收：1,615 个文件哈希、161,958 个行哈希和全局业务键全部通过；1,552 个继承
  gzip 与来源逐字节一致；根目录/分区目录 0700、3,233 个文件全部 0600；
- schema v4 记录时间倒序 6、零时间 9、零行情占位 6。进一步逐行审计发现 3 条 U 类型
  零时间记录同样为 `close=0`、`pct_chg=-100`，辅助行情字段为 0 或空，仅因
  `limit_amount` 为空而未命中“全部非空且为 0”的旧规则；实际零行情占位应为 9；
- `manifest.json` / `run.json` / `summary.csv` SHA-256：
  `94722d67c839172ed02e329bcaab0fa3725a5c9c9ff72f7838966532181dd6b6` /
  `f1fd77c36d13729acf6f7fc195299d6b465b3ffbbc381d4e5cfca4f21bb2ac24` /
  `b094d8b2facabf9e276b75ed10f1dcd45f1d6c16dee0f0dfd0b1b8002299a30f`；
- 数据库独立验收为只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行；
- 结论：采集数据、哈希和继承证据完整，但研究排除标记漏记 3 行，schema v4 运行禁止发布。

schema v5 离线修复与全量继承演练：

- 冻结提交：`c7b071b`；
- 零行情占位改为：`close=0`、`pct_chg=-100`，其余辅助行情字段逐项允许 0 或空；任一
  辅助字段非零则不标记；原始文本和行哈希继续保持不变；
- `--seed-run` 只接受配置、清单、权限、文件、逐行哈希、请求和 schema v4 旧质量计数
  全部通过的来源，再以 schema v5 规则重算新侧车；
- 14 项专项离线测试通过；对完整资产复算为时间倒序 6、零时间 9、零行情占位 9；
- 临时继承演练重验并复制 1,615 个分区、161,958 行，schema v5 新计数全部一致，数据库
  修改 0 行；临时目录已自动删除，未调用 Tushare 或数据库；
- 该实现已冻结提交；真实 API 回归结果见下一节。全区间 schema v5 清单生成并独立验收前，
  schema v4 全量运行仍不得发布。

schema v5 20260428 真实回归及独立验收：

- 固定提交：`62228e673c5d720da08c21a75e0ab5615e3b46b2`；运行目录：
  `reports/limit_list_d_backfill_dry_run_20260428_20260428_62228e673c5d/`；run_id：
  `aa58ff07-a6ce-49bb-9a9f-0de5d0d809b9`；
- 授权与实际请求 4/4 次，`max_attempts=1`，无重试；交易日历 1 次、U/D/Z 各 1 次；
- 103 行、103 个唯一键、重复 0；U/D/Z 为 60/30/13，三类均为 `single`；
- 源质量：时间倒序 0、零时间 2、零行情占位 2；D `600084.SH` 与 U `603272.SH` 均为
  `close=0`、`pct_chg=-100`，后者 `limit_amount` 为空，schema v5 正确标记两者；
- 独立复算 103/103 个行哈希一致，gzip、summary、业务键、日期、类型和请求勾稽均通过；
  运行根目录/分区目录 0700，全部 5 个文件 0600；
- manifest / run / summary / gzip / 侧车 SHA-256：
  `e7946d1858c512d13e12ade85f9882d63a7b9c12d9dcac5a804205a186462362` /
  `2e27f3bf3b4661c9042143805e1d91163e1589c5f8d51adbb552cf87de1ee88b` /
  `8eb938467739603c5f2cf08aed7403fe0afaac68f9349076f549019a5d725f3b` /
  `3518954663116d91efd2eff08dc750e4535f0a8a3c8c01ca40e22fb03e696fc7` /
  `bf8e94db3d4c7c5eb10bb5da2c4219c10d991d093d6beabf6a8d9c0d6977d7a3`；
- 数据库独立验收为只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行；
- 审计结论：空辅助字段占位漏标已闭环，可进入 schema v5 全量继承的权限评审。

schema v5 全区间继承及独立验收：

- 固定提交：`30be30c314e531ed58de589b550ae76e1587769a`；运行目录：
  `reports/limit_list_d_backfill_dry_run_20191128_20260728_30be30c314e5/`；run_id：
  `9ade3bf4-3c56-412a-a7a5-ecb425573a6d`；
- 来源：schema v4 完整运行 `a4aed7f5-756c-453b-b005-6a3c590438a0`，来源 manifest
  SHA-256 为 `94722d67c839172ed02e329bcaab0fa3725a5c9c9ff72f7838966532181dd6b6`；
- 继承并复核 1,615/1,615 个分区、161,958 行和同数唯一业务键；U/D/Z 总计为
  99,648/25,334/36,976；
- 授权与实际请求 4/1 次，`max_attempts=1`；唯一请求为交易日历，session 新增交易日 0，
  没有重新抓取 U/D/Z；累计分区采集请求 4,886 次全部来自继承证据；
- 独立验收：161,958/161,958 行哈希、1,615/1,615 文件哈希、1,615/1,615 gzip 来源
  字节一致和 1,615/1,615 侧车来源证明全部通过；全局业务键重复为 0；
- 源质量：时间倒序 6、零时间 9、零行情占位 9；9 个占位业务键逐条复核一致；
- 权限：运行根目录/分区目录 0700，3,233 个文件全部 0600；
- manifest / run / summary SHA-256：
  `27ac82615d4244f74866be6cefe2f5f7a39f46a64f7fe22ea8cbbb2361d96379` /
  `c14eb64d4e6122df5314fbd0500b12b3f50a5a1bc67d302aa042c2030b17a221` /
  `56f63a074db0131acb37eea1359529fc71b8b11b4740a275abe4df25856cd508`；
- 数据库独立验收为只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行；
- 审计结论：schema v5 全量资产可作为发布来源，schema v4 运行继续禁止发布。

## 7. 失败门禁

以下任一情况立即失败并写入脱敏错误摘要：

- 权限、限流或网络错误超过有限重试；
- 返回缺字段、其他日期或其他 `limit` 类型；
- 未分片类型命中 2,500 行后，任一交易所分片再次命中上限；
- 交易所分片日期、类型、代码后缀、业务键互斥、总行数或请求勾稽不一致；
- 三种类型全部为空；
- 业务键为空或重复；
- 金额、市值、封单额、开板数或连板数为负；
- `open_times` 或 `limit_times` 不是整数；
- 封板时间既不是 `"0"` 哨兵、5–6 位纯数字紧凑 `HHMMSS`（5 位仅允许表示被移除的
  前导零），也不是 `HH:MM:SS`；
- 已有 gzip、侧车、请求参数、行哈希、类型计数或质量标记不一致；
- 分区目录权限不是 0700；
- Git、脚本或依赖 SHA-256 漂移；
- `raw_limit_list_d` 不再为空。

失败后不得手工修改 CSV、JSON 或哈希。先定位来源问题；需要改变字段或时间规则时，必须
同步数据字典、采集设计、测试和新运行清单。

`first_time > last_time` 不再属于硬失败：这是已观察到且可复现的源端历史质量异常。
schema v5 继承 schema v4 的源值、分片和行哈希规则，并允许占位辅助字段为 0 或空；任何
漏记、计数不一致、擅自交换字段、把 `"0"` 当午夜或在研究层使用零行情占位行仍属于错误。
旧 schema v3/v4 运行不得直接 `--resume`；当前 schema v5 只允许由 `--seed-run` 在
schema v4 来源和目标复核全部通过后继承到新目录。

## 8. 后续权限边界

1. 实现绑定 schema v5 清单、冻结提交、脚本/依赖/逐行哈希的发布计划、目标备份、发布、
   独立验收和按 run_id 回滚工具，并完成离线测试；
2. 隔离测试库发布/回滚演练；
3. 生产备份与发布 dry-run；
4. 生产正式发布和发布后独立只读验收。

本手册和 dry-run 工具不授权任何数据库写入。
