# `stk_auction` 历史回补 dry-run 工具设计

> 状态：回补工具（18 项离线测试）与独立验收器（9 项离线测试）已实现（2026-08-07）；
> 全区间 dry-run 与独立验收已完成（冻结提交 `f907774`），发布流程待执行。

## 1. 目标与边界

目标：把 Tushare `stk_auction`（盘前集合竞价）历史数据下载为可复现、可续跑的本地只读
资产，为后续发布与「逆势首板」研究提供竞价强弱、竞价成交额和高开过滤字段。

边界：

- 只生成本地 dry-run 资产，不写数据库、不接入 `run_daily.py`；
- 只做原始层（`raw_stk_auction`），不做研究层加工；
- 9:25 最终集合竞价结果约在 9:26–9:29 可用；本工具只冻结原始值，不承诺任何决策时点。

## 2. 接口与数据边界（探针证据 2026-07-28）

| 项目 | 值 |
|---|---|
| 权限 | 盘前集合竞价独立权限，2026-07-28 只读调用验证成功 |
| 字段 | `ts_code`、`trade_date`、`vol`、`price`、`amount`、`pre_close`、`turnover_rate`、`volume_ratio`、`float_share` |
| 代码语义 | 返回股票、ETF、可转债等全部证券（20260728 实测 7,865 条，其中 A 股 5,532）；原始层不按代码前缀删减 |
| 业务键 | `(trade_date, ts_code)` |
| 请求方式 | 单请求/交易日，无分页 |
| 最早非空日 | `20250116`（20250102–20250115 已检查交易日均为空） |
| 容量估算 | 369 个交易日（20250116–20260728）、约 290 万行 |

容量估算只用于安排时间与请求额度，不是历史完整性验收目标。

## 3. 分层与质量标记

- 写入目标：`raw_stk_auction`（008 迁移已建、当前为空），字段与原表一致，保留接口
  原值，无金额/数量换算。
- 每行强制保存溯源：`ingest_run_id`、`fetched_at`、`available_at`、
  `availability_quality`、`history_quality`、`source_endpoint`、`source_row_hash`。
- 历史回填统一 `availability_quality='unknown'`、`available_at=NULL`；
  `history_quality` 从 `20250116` 起按 `documented_history` 标记，发布前以 Tushare
  官方文档承诺范围复核；无法证明的字段不得升级为当时真实可得。

## 4. 工具边界（`scripts/backfill_stk_auction_dry_run.py`）

工具会：

- 冻结 Git 提交、脚本 SHA-256，要求工作树干净；
- 通过 Tushare 交易日历枚举区间内开市日，结束日取执行时最近已完成交易日；
- 每日单次请求 `stk_auction(trade_date=...)`；
- 校验字段集合、日期、业务键、`ts_code` 格式（6 位数字 + 交易所后缀，含 SH/SZ/BJ
  及 ETF/可转债等全部证券）与数值字段（可解析、非负）；
- 允许整日空集并显式记录；
- 每个交易日写一个确定性 gzip CSV 分区和 JSON 审计侧车，逐行生成可从 CSV 复算的
  `source_row_hash`；
- 每次续跑前重验已有文件哈希、逐行哈希、表头、日期、业务键和权限；
- 使用 PostgreSQL 只读事务确认 `raw_stk_auction` 仍为 0 行；
- 请求预算为包含失败重试的硬上限（默认 1,000，全区间约 372 日 × 1 请求），限速
  每分钟 120 次；达到预算或 `--max-trade-dates` 后安全结束为 `partial`，支持原目录续跑。

工具不会：

- 写 `raw_stk_auction`、运行台账或任何数据库表；
- 覆盖已有分区文件；
- 在 Git 提交、脚本 SHA 或固定参数变化后继续旧运行；
- 提供 `--apply`、发布或覆盖生产分区的入口。

## 5. 输出结构

```text
reports/stk_auction_backfill_dry_run_20250116_YYYYMMDD_GIT提交/
├── run.json
├── manifest.json
├── summary.csv
└── partitions/
    ├── 20250116.csv.gz
    ├── 20250116.json
    └── ...
```

`reports/` 已被 Git 忽略。目录权限 0700、文件权限 0600；完整 dry-run 目录是后续发布
输入证据，完成前不得移动、删除或手工编辑。

## 6. 失败门禁

以下任一情况立即失败并写入脱敏错误摘要：

- 权限、限流或网络错误超过有限重试；
- 返回缺字段、其他日期或非法代码格式；
- 业务键为空或重复；
- 数值字段不可解析或为负（`vol`/`price`/`amount`/`pre_close`/`turnover_rate`/
  `volume_ratio`/`float_share`）；
- 已有 gzip、侧车、请求参数、行哈希、业务键或权限不一致；
- 分区目录权限不是 0700；
- Git、脚本或依赖 SHA-256 漂移；
- `raw_stk_auction` 不再为空。

失败后不得手工修改 CSV、JSON 或哈希；需要改变字段或校验规则时，必须同步数据字典、
采集设计、测试和新运行清单。

## 7. 决策时点与未来信息隔离（研究层预留）

- `stk_auction` 是 9:25 最终集合竞价结果，约在 9:26–9:29 可取得；用于盘中决策时必须
  从 9:30 连续竞价开始模拟成交，不能宣称以同一次 9:25 集合竞价价格成交。
- `availability_quality='unknown'` 的历史字段默认禁止用于盘中选股；研究层将按
  「盘前、盘中、收盘后」决策时点标注，回测禁止未来穿越。
- 竞价强弱、竞价成交额与高开过滤的具体指标在研究层设计，本阶段只建原始层。

## 8. 验收与后续权限边界

1. 离线测试：`tests/test_stk_auction_backfill_dry_run.py` 18 项与
   `tests/test_verify_stk_auction_dry_run.py` 9 项通过（全量 159 项、4 项 PostgreSQL
   只读集成测试按设计跳过）。
2. 独立验收器 `scripts/verify_stk_auction_dry_run.py` 已实现：从 raw CSV 逐行复算
   哈希与代码后缀、复验数值口径，不信任侧车与清单声明，并绑定冻结提交。
3. 全区间 dry-run 于干净提交 `f907774` 完成并验收通过：20250116–20260806、376 个
   交易日、2,908,410 行、同数唯一业务键、空日 0、分区请求 378（含重试）/ 会话请求
   379（含 1 次交易日历）、数据库 0 写入；manifest SHA-256
   `e2e26e3e...c412bc`，CSV 逐行哈希与代码/数值口径全部通过。
4. 后续按 `kpl_concept_cons` 先例分步推进：发布计划（只读）→
   空目标备份（只读）→ 隔离测试库发布/验收/回滚演练 → 生产 dry-run → 生产正式发布
   （单独授权）→ 按 `run_id` 回滚（破坏性操作，仅异常时单独授权）。
5. 发布后与 `limit_event_normalized` 的衔接（竞价强度、成交额、高开过滤）在规范化
   研究层设计，本阶段不实现。
