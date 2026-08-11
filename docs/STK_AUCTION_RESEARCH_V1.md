# `stk_auction` 竞价研究层 v1 设计契约

> 状态：v1 已实现并验收（2026-08-09），D6 已拍板并完成生产回填（2026-08-11）。
> 输入依赖已发布的生产原始表
> `raw_stk_auction`（20250116–20260806，376 日 / 2,908,410 行，空日 0）；只读、不写
> 生产库、不接入 `run_daily.py`。

## 1. 目标与边界

把 Tushare `stk_auction`（9:25 盘前集合竞价）原始数据加工为两个本地研究资产，为
「小本金主板首板打板」评分模型提供竞价强弱、竞价成交额与高开过滤字段：

1. `auction_stock_day`：个股日级竞价指标（高开幅度、竞价成交额、量比、换手）；
2. `auction_market_day`：全市场日级竞价概况（环境过滤：竞价总量、高开广度）。

非目标：

- 不创建数据库表/视图/临时表；不修改策略或日报；不调用 Tushare（交易日取自
  `raw_stk_auction` 自身日期，避免新请求）；
- 不按代码前缀删减证券：与原始层一致，保留股票、ETF、可转债等全部证券口径；
- 不计算涨停价/打板空间类指标（依赖涨跌停幅度规则、ST 判定与除权除息对齐，v1 输入
  不含名称/标记列，由 v2 事件衔接层承担）；
- 不做事件衔接（昨日首板/炸板今日竞价表现等候选池字段），依赖 T1
  「`limit_event_normalized` 接入研究流程」决策后进入 v2；
- 历史竞价数据默认视为当时真实可得：D6 已拍板并回填
  `availability_quality='documented'`、`available_at=09:29:00+08`，输出默认
  `pre_open`（见 §7）。

## 2. 输入与口径

| 输入 | 用途 | 关键列 |
|---|---|---|
| `raw_stk_auction` | 竞价原始值 | `trade_date`、`ts_code`、`vol`、`price`、`amount`、`pre_close`、`turnover_rate`、`volume_ratio`、`float_share` |

单位与语义（依据 2026-07-28 真实只读探针，发布前以 Tushare 官方文档复核）：

- `amount ≈ price × vol`：`amount` 为竞价成交额（元）、`vol` 为竞价成交量（股）；
- `turnover_rate ≈ vol / (float_share × 10000) × 100`：`float_share` 为流通股本
  （万股）、`turnover_rate` 为竞价换手率（百分数）；
- `volume_ratio` 为源端量比原值，不换算；
- `pre_close` 为前收盘价（未复权），仅用于高开幅度计算，不做复权处理。

日期范围：`raw_stk_auction` 全部已发布交易日（20250116–20260806）。原始层不删减
证券，研究层同口径；`ts_code` 校验沿用 `^\d{6}\.[A-Z]+$`（含 SH/SZ/BJ 及 ETF/可转债
等全部证券）。

## 3. 输出粒度与指标

### 3.1 `auction_stock_day`（个股竞价指标）

唯一业务键 `(trade_date, ts_code)`；有竞价数据的证券一行，无竞价数据的证券不出现。

| 字段 | 口径 |
|---|---|
| `price` / `pre_close` | 源端原值（竞价价、前收盘价） |
| `gap_pct` | `(price / pre_close - 1) × 100`，保留 6 位；`pre_close` 缺失或 ≤ 0 → 空 |
| `auction_vol` | `vol` 原值（股） |
| `auction_amount` | `amount` 原值（元） |
| `turnover_rate` / `volume_ratio` / `float_share` | 源端原值（换手率 %、量比、流通股本万股） |
| `amount_rank` | 当日全证券按 `auction_amount` 降序排名（并列同号，1 为最大）；无成交额 → 排最后 |
| `gap_sign` | `gap_pct` 符号：`positive` / `zero` / `negative` / `unknown`（仅观测口径，不设阈值） |
| `auction_symbol_count` | 当日全证券有竞价数据总数（供参考，与 `auction_market_day.symbol_count` 一致） |
| `decision_time_scope` 等 5 列 | 决策时点与历史可信声明（见 §4） |
| `row_hash` | 可从 CSV 复算的逐行哈希 |

### 3.2 `auction_market_day`（全市场竞价概况）

唯一业务键 `(trade_date)`；仅基于竞价数据自身，不含事件层。

| 字段 | 口径 |
|---|---|
| `symbol_count` | 当日有竞价数据的证券数（全证券口径） |
| `amount_total` | 当日竞价成交额合计（元） |
| `gap_positive_count` / `gap_negative_count` / `gap_zero_count` | 高开/低开/平开家数（仅 `gap_pct` 可计算的证券） |
| `gap_positive_ratio` | `gap_positive_count / (可计算 gap 家数)`，保留 6 位 |
| `mean_gap_pct` / `max_gap_pct` | 高开幅度均值/最大值 |
| `mean_amount` | 当日平均竞价成交额（元） |
| `decision_time_scope` 等 5 列 | 决策时点与历史可信声明（见 §4） |
| `row_hash` | 可从 CSV 复算的逐行哈希 |

v1 不输出主观阈值/分桶（如“强/弱竞价”“高开超 3%”），只产出原始值、占比与排名，
阈值由下游评分模型决策，避免把研究层与模型假设耦合。

## 4. 决策时点与未来信息隔离

- 输入表 `raw_stk_auction` 当前发布行全部为 `availability_quality='documented'`、
  `available_at=09:29:00 Asia/Shanghai`（D6 回填）；工具按表断言质量画像
  （`history_quality='documented_history'` 且 `availability_quality='documented'`、
  `available_at IS NOT NULL`），任何不符直接拒绝。
- 因此所有输出行默认 `decision_time_scope='pre_open'`、
  `eligible_pre_open=true`、`eligible_intraday=false`、
  `pit_safe_historical_claim=true`——与 v1 基线（`post_close_only`）相比，
  D6 拍板后允许把 9:25 竞价事实用于盘前决策。
- `gap_pct`、`auction_amount`、`volume_ratio` 等在 9:25–9:29 即真实可得
  （D6 已按“9:26–9:29 可得”回填），可用于盘前选股；盘中成交仍须从 9:30
  连续竞价开始模拟，不能宣称以同一次 9:25 集合竞价价格成交。

## 5. 审计指标（dry-run 附带输出）

- 输入质量断言违规计数（应为 0）；
- 数值口径复验：`amount / (price × vol)` 与
  `turnover_rate / (vol / (float_share × 10000) × 100)` 的比率分布（探针同款口径，
  只审计，不阻断）；
- 全部证券 vs A 股口径计数（A 股近似：`^\d{6}\.(SH|SZ|BJ)$` 且首位为 0/3/6/8，
  仅观测，不删减数据）；
- `gap_pct` 不可计算行数（`pre_close` 缺失或 ≤ 0）；
- 每文件行数、唯一业务键、哈希、权限与冻结提交勾稽。

## 6. 工具与输出结构

工具 `scripts/build_stk_auction_research_dry_run.py`（无 `--apply`、不写库、可测试），
行为对齐 `build_kpl_concept_research_dry_run.py`：

- 要求工作树干净，冻结 Git 提交与脚本/契约 SHA-256；
- 日期范围默认 `(raw_stk_auction min, max)`，可用参数覆盖；
- 在 PostgreSQL `transaction_read_only=on` 事务内读 `raw_stk_auction`，结束时显式回滚；
- 按交易日流式计算与写入，避免全量内存驻留；只向 Git 忽略的 `reports/` 写两个 gzip
  CSV、`summary.csv`、`audit.json`、`manifest.json`；目录 0700、文件 0600；每行生成
  可从 CSV 复算的 `row_hash`；
- 每次续跑前重验已有文件哈希与权限；参数变化后禁止继续旧运行。

```text
reports/stk_auction_research_dry_run_20250116_20260806_GIT提交/
├── manifest.json
├── summary.csv
├── audit.json
├── auction_stock_day.csv.gz
└── auction_market_day.csv.gz
```

机器可读契约：`schemas/stk_auction_research_v1.json`（字段顺序、布尔列、解析规则，
schema_version=1）。

## 7. 决策点与升级路径

| 编号 | 决策点 | 现状 | 阻断/影响 |
|---|---|---|---|
| D6 | 历史 `raw_stk_auction` 行的 `available_at` 是否按“9:26–9:29 可得”回填，从而允许 `eligible_pre_open=true` | **已拍板（方案 A）**：按 9:26–9:29 可得回填，生产已发布（run_id `fa3d940e…`） | 全表翻转为 `documented`/`09:29:00+08`，研究层默认 `pre_open`；盘中成交模拟仍从 9:30 开始 |
| D7 | v2 事件衔接：基于 `limit_event_normalized`（昨日首板/连板/炸板 × 今日竞价）构建候选池粒度 | 未拍板 | 依赖 T1（`limit_event_normalized` 接入研究流程） |
| D8 | 竞价研究资产发布路径（版本化仓库 vs 研究库） | 未拍板，沿用“版本化仓库 + 冻结验收” | 与概念研究层发布决策一并收口 |

持续采集上线后，当日新采行按 `available_at` 实际可得时点标记，与 D6 回填的历史行
口径一致（均为 `documented`），工具断言保持“全表 documented + `available_at`
非空”；如未来出现按真实可得时点细分的行（如盘中分批可得），再细化断言并分别输出。

## 8. 验收与发布门禁

- 离线测试 `tests/test_stk_auction_research_dry_run.py`：计算模块与构建器测试（字段
  口径、决策时点、排名确定性、CSV 哈希一致性），实现时补齐；
- 独立验收器 `scripts/verify_stk_auction_research_dry_run.py`：dry-run 通过后按
  `kpl_concept_cons` 研究层先例补齐（逐行复算哈希、业务键唯一、数值口径、权限、
  清单勾稽与零写入门禁）；
- dry-run 通过前不生成发布计划；发布授权按每阶段独立执行；
- 验收通过前不接入 `run_daily.py`，不覆盖既有策略产出。
