# `kpl_concept_cons` 研究层 v1 设计契约

状态：设计 + 工具实现（2026-08-07），dry-run 未执行。输入依赖已发布的生产原始表
`raw_kpl_concept_cons`（20241014–20260806，443 日 / 4,100,070 行）与 `raw_kpl_list`
（20180102–20260728，578,056 行）；只读、不写生产库、不接入 `run_daily.py`。

## 1. 目标与边界

把题材成分与 KPL 涨停事件关联，生成三个本地研究资产：

1. `concept_day`：题材日级指标（题材强度）；
2. `concept_stock_day`：题材-股票日级梯队（同题材梯队）；
3. `stock_concept_day`：股票日级题材概况（板块扩散）。

非目标：

- 不创建数据库表/视图/临时表；不修改策略或日报；
- 不调用 Tushare（交易日取自已发布的成分表日期，避免新请求）；
- 不把历史回填描述为当时真实可得（统一 `post_close_only`）；
- 不在 v1 判断题材“强弱”主观阈值，只产出原始值、占比与排名，阈值由下游模型决策；
- 不在 v1 验证题材名称与 `kpl_list.theme` 的映射（映射覆盖率仅以审计指标输出）。

## 2. 输入与口径

| 输入 | 用途 | 关键列 |
|---|---|---|
| `raw_kpl_concept_cons` | 题材成分、热度、题材名 | `trade_date`、`ts_code`（题材代码）、`name`（题材名）、`con_code`（证券代码）、`hot_num` |
| `raw_kpl_list` | 证券日级涨停事件与封板字段 | `trade_date`、`ts_code`、`tag`、`lu_time`、`bid_amount`、`status`、`limit_order`、`lu_limit_order`、`amount` |

事件映射沿用 `limit_event_normalized` v1：`涨停`/`自然涨停` → `U`，`跌停` → `D`，
`炸板` → `Z`；`竞价` 是附加标签，不单独构成事件。只有 `竞价` 标签的股票日不进入任何
事件计数。

日期范围：成分表全部已发布交易日（20241014–20260806）。`raw_kpl_list` 覆盖到
20260728，20260729–20260806 只有成分数据、无 KPL 事件；这两天照常产出题材日指标
（成员数、热度），事件计数为 0 并显式标记 `kpl_events_missing=true`。

## 3. 输出粒度与指标

### 3.1 `concept_day`（题材强度）

唯一业务键 `(trade_date, concept_code)`。

| 字段 | 口径 |
|---|---|
| `hot_num` | 源端热度原值 |
| `member_count` | 当日去重成分股数 |
| `u_member_count` / `d_member_count` / `z_member_count` | 当日成分股中带 U/D/Z 事件的去重家数 |
| `u_member_ratio` | `u_member_count / member_count`（成分股涨停占比） |
| `market_u_count` | 当日全市场 U 家数（`raw_kpl_list` 全量） |
| `u_market_share` | `u_member_count / market_u_count`（当日涨停池中该题材份额） |
| `hot_rank` | 当日按 `hot_num` 降序的题材排名（并列同号，1 为最热） |
| `kpl_events_missing` | `true` 当该日无 `raw_kpl_list` 数据（20260729 起） |

### 3.2 `concept_stock_day`（同题材梯队）

唯一业务键 `(trade_date, stock_code, concept_code)`；一股可属多题材，逐题材一行。

| 字段 | 口径 |
|---|---|
| `has_u` / `has_d` / `has_z` | 该股当日是否有 U/D/Z 事件 |
| `board_streak` | 从 `kpl_list.status` 解析：`N连板` → N、`首板` → 1；解析失败为 NULL |
| `board_streak_unparsed` | `true` 当 `status` 存在但无法按规则解析 |
| `lu_time` | U 事件的 `lu_time` 原值（封板时间，事后路径标签） |
| `bid_amount` / `lu_limit_order` / `limit_order` | 封单字段原值，无换算 |
| `concept_u_rank` | 同一 `(trade_date, concept_code)` 内 U 成员排序：`board_streak` 降序 → `lu_time` 升序 → `bid_amount` 降序 → `stock_code` 升序（确定性） |
| `is_top3_u_member` | `concept_u_rank <= 3`（仅当该题材当日有 U 事件） |

非 U 成员（含 D/Z 与无事件成员）`concept_u_rank` 为 0、`is_top3_u_member=false`。

### 3.3 `stock_concept_day`（板块扩散）

唯一业务键 `(trade_date, stock_code)`。

| 字段 | 口径 |
|---|---|
| `concept_count` | 当日所属题材数 |
| `u_concept_count` | 所属题材中当日至少 1 家 U 的题材数 |
| `broad_u_concept_count` | 所属题材中当日 U 家数 ≥ 3 的题材数（扩散强度） |
| `max_hot_num` / `mean_hot_num` | 所属题材热度的最大/均值 |
| `max_u_member_count` | 所属题材中最大 U 家数 |
| `mean_u_member_ratio` | 所属题材 `u_member_ratio` 均值 |

## 4. 决策时点与未来信息隔离

- 两输入表当前发布行全部为 `availability_quality='unknown'`、`available_at=NULL`；
  工具按表断言质量画像（`raw_kpl_concept_cons`=`documented_history`、
  `raw_kpl_list`=`availability_unknown`），任何非 unknown 或画像不符的行直接拒绝。
- 因此所有输出行 `decision_time_scope='post_close_only'`、
  `eligible_pre_open=false`、`eligible_intraday=false`、
  `pit_safe_historical_claim=false`。
- `lu_time`、`bid_amount`、封单量等是盘中才知道的路径标签，只允许收盘后研究引用，
  禁止用于历史盘中打板信号；前向观测（`observed_forward`）建立前不得升级。
- `hot_num` 与成分列表同样是“历史可得时间未知”，盘前/盘中使用一律禁止。

## 5. 审计指标（dry-run 附带输出）

- 题材名 ↔ `kpl_list.theme` 映射覆盖率：将 `theme` 按逗号分词后与题材名精确匹配的
  覆盖率与未命中样例数（只审计，不阻断）。
- 无任何 U 成员的题材日计数；无事件成分股计数。
- 每文件行数、唯一业务键、哈希、权限与冻结提交勾稽。

## 6. 工具与输出结构

工具 `scripts/build_kpl_concept_research_dry_run.py`（无 `--apply`、不写库、可测试）：

- 要求工作树干净，冻结 Git 提交与脚本/契约/SQL SHA-256；
- 日期范围默认 `(成分表 min, max)`，可用参数覆盖；
- 在 PostgreSQL `transaction_read_only=on` 事务内读两张 raw 表，结束时显式回滚；
- 只向 Git 忽略的 `reports/` 写三个 gzip CSV、`summary.csv`、`audit.json`、
  `manifest.json`；目录 0700、文件 0600；每行生成可从 CSV 复算的 `row_hash`；
- 每次续跑前重验已有文件哈希与权限；参数变化后禁止继续旧运行。

```text
reports/kpl_concept_research_dry_run_20241014_20260806_GIT提交/
├── manifest.json
├── summary.csv
├── audit.json
├── concept_day.csv.gz
├── concept_stock_day.csv.gz
└── stock_concept_day.csv.gz
```

机器可读契约：`schemas/kpl_concept_research_v1.json`（字段顺序、布尔列、解析规则）。

## 7. 验收与发布门禁

- 独立验收器 `scripts/verify_kpl_concept_research_dry_run.py`（本阶段先实现构建工具，
  验收器与发布工具链在 dry-run 通过后按先例补齐）：
  逐行复算哈希、业务键唯一、数值口径、权限、清单勾稽与零写入门禁；
- dry-run 通过前不生成发布计划；发布授权按每阶段独立执行。
