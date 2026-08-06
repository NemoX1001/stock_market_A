# `kpl_concept_cons` 历史回补 dry-run 工具设计

状态：设计草案（2026-08-06），未实现。依据 2026-07-28 真实只读探针证据与
`kpl_list`/`limit_list_d` 回补先例编写；本阶段只生成设计与 dry-run 工具规格，不写
生产库、不接入 `run_daily.py`。

## 1. 目标与边界

补齐阶段 C 第三个数据源的历史题材成分（20241014 起），与 `kpl_list` 关联后支持
题材强度、板块扩散和同题材梯队研究。

非目标：

- 不写数据库、不创建台账、不修改 `run_daily.py` 或任何策略结果；
- 不把历史回填描述为当时真实可得（统一 `availability_quality='unknown'`）；
- 不在本阶段验证 `con_code/con_name` 与 `kpl_list.theme` 的映射关系。

## 2. 接口与数据边界（探针证据 2026-07-28）

| 项目 | 值 |
|---|---|
| 权限 | 5000 积分，2026-07-29 只读调用验证成功 |
| 字段 | `ts_code`、`name`、`con_name`、`con_code`、`trade_date`、`desc`、`hot_num` |
| 代码语义 | `ts_code` 为概念代码（形如 `000111.KP`）；`con_code` 为成分股代码（形如 `600000.SH`，后缀限 SH/SZ/BJ）；`name` 为概念名、`con_name` 为成分股名 |
| 业务键 | `(trade_date, ts_code, con_code)`（一股可属多个题材） |
| 分页 | `limit=3000, offset=3000*k`；20260728 实测 5 页、13,449 行 |
| 最早非空日 | `20241014`（20241008–20241011 均为空） |
| 容量估算 | 436 个交易日、约 5 页/日、约 2,180 请求、约 586 万行 |

容量估算只用于安排时间与请求额度，不是历史完整性验收目标；历史上榜题材数量会随
行情变化。

## 3. 分层与质量标记

- 写入目标：`raw_kpl_concept_cons`（008 迁移已建、当前为空），字段与原表一致，保留
  接口原值；`hot_num` 为整数热度，无金额换算。
- 每行强制保存溯源：`ingest_run_id`、`fetched_at`、`available_at`、
  `availability_quality`、`history_quality`、`source_endpoint`、`source_row_hash`。
- 历史回填统一 `availability_quality='unknown'`、`available_at=NULL`；
  `history_quality` 从 `20241014` 起按 `documented_history` 标记，发布前以 Tushare
  官方文档承诺范围复核；无法证明的字段不得升级为当时真实可得。

## 4. 工具边界（`scripts/backfill_kpl_concept_cons_dry_run.py`）

工具会：

- 冻结 Git 提交、脚本/运行时/探针 SHA-256，要求工作树干净；
- 通过 Tushare 交易日历枚举区间内开市日，结束日取执行时最近已完成交易日；
- 每日按 `offset` 分页请求，直到返回行数 `<3000` 或达到页数上限（默认 50）；
- 校验字段集合、日期、业务键、跨页重叠、行数勾稽和代码后缀；
- 允许整日空集并显式记录（探针已确认 20241008–20241011 为空），连续空日阈值写入清单；
- 每个交易日写一个确定性 gzip CSV 分区和 JSON 审计侧车，逐行生成可从 CSV 复算的
  `source_row_hash`；
- 每次续跑前重验已有文件哈希、逐行哈希、表头、日期、业务键和权限；
- 使用 PostgreSQL 只读事务确认 `raw_kpl_concept_cons` 仍为 0 行；
- 请求预算为包含失败重试的硬上限（默认 9,000），限速每分钟 120 次；达到预算或
  `--max-trade-dates` 后安全结束为 `partial`，支持原目录续跑。

工具不会：

- 写 `raw_kpl_concept_cons`、运行台账或任何数据库表；
- 覆盖已有分区文件；
- 在 Git 提交、脚本 SHA 或固定参数变化后继续旧运行；
- 提供 `--apply`、发布或覆盖生产分区的入口。

## 5. 输出结构

```text
reports/kpl_concept_cons_backfill_dry_run_20241014_YYYYMMDD_GIT提交/
├── run.json
├── manifest.json
├── summary.csv
└── partitions/
    ├── 20241014.csv.gz
    ├── 20241014.json
    └── ...
```

`reports/` 已被 Git 忽略。目录权限 0700、文件权限 0600；完整 dry-run 目录是后续发布
输入证据，完成前不得移动、删除或手工编辑。

## 6. 失败门禁

以下任一情况立即失败并写入脱敏错误摘要：

- 权限、限流或网络错误超过有限重试；
- 返回缺字段、其他日期或其他代码后缀；
- 业务键为空或重复；
- 跨页重叠无法解释，或合并行数少于上一页累计；
- 单日连续请求达到页数上限仍未取完（疑似 3000 行截断未收敛）；
- `hot_num` 为负数或非整数；
- 已有 gzip、侧车、请求参数、行哈希、业务键或权限不一致；
- 分区目录权限不是 0700；
- Git、脚本或依赖 SHA-256 漂移；
- `raw_kpl_concept_cons` 不再为空。

失败后不得手工修改 CSV、JSON 或哈希；需要改变字段或分页规则时，必须同步数据字典、
采集设计、测试和新运行清单。

## 7. 验收与后续权限边界

1. 独立验收 `scripts/verify_kpl_concept_cons_dry_run.py`（已实现，2026-08-06）：逐行复算哈希、业务键唯一、
   每日/全量汇总勾稽、文件 SHA-256、0700/0600 权限、代码与契约绑定、零写入门禁。
2. 按 `kpl_list` 先例分步推进：发布计划（只读）→ 空目标备份（只读）→ 隔离测试库
   发布/验收/回滚演练 → 生产 dry-run → 生产正式发布（单独授权）→ 按 `run_id` 回滚
   （破坏性操作，仅异常时单独授权）。
3. 发布后与 `kpl_list` 的关联（题材强度、板块扩散、同题材梯队）在规范化研究层设计，
   本阶段不实现。

## 8. 与规范化研究层的衔接（预留）

- `theme_membership_daily`（股票—题材关系）是本源的目标派生表；本期只建原始层。
- `con_code/con_name` 与 `kpl_list.theme` 的映射必须先做只读抽样核验，验证前禁止
  互相回填或跨源比较。
