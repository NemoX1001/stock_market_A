# 项目资料地图

更新日期：2026-12-05

本地图回答“应该先读什么、某类资料在哪里”。它不复制 128 份文档的全部内容；
逐资产说明仍以 `docs/TECHNICAL_INDEX.md` 为准。

## 1. 四个接手入口

| 入口 | 用途 |
|---|---|
| `AGENTS.md` | Codex CLI 的仓库级规则、安全边界、验证和文档同步要求 |
| `docs/CODEX_CLI_HANDOFF.md` | 最近交接快照、Git/工作树事实、启动命令和已知风险 |
| `TASKS.md` | 唯一当前任务台账；历史文档中的“下一步”不自动等于现行任务 |
| `PROJECT_STATUS.md` | 生产基线和历史阶段长台账；用于追溯，不用于替代当前任务表 |

补充总索引：`docs/TECHNICAL_INDEX.md` 逐项说明代码、契约、测试、文档和报告资产；
`CHANGELOG.md` 记录用户可见变更；`README.md` 提供最短运行入口。

## 2. 规范与通用设计

| 资料 | 内容 |
|---|---|
| `docs/DEVELOPMENT_STANDARD.md` | 状态三态、开发流程、数据契约、待办与决策登记 |
| `docs/ARCHITECTURE.md` | 系统组件、数据流和职责边界 |
| `docs/DATA_DICTIONARY.md` | 字段、单位、主键、业务口径 |
| `docs/RELIABILITY.md` | 幂等、事务、质量门禁和已知边界 |
| `docs/PIPELINE.md` | 每日流水线步骤、输入输出和失败规则 |
| `docs/OPERATIONS.md` | 配置、日常运行、恢复、发布和数据库演练 |

规范优先级：机器可读 `schemas/*.json` 约束具体研究版本；SQL 迁移约束数据库结构；
设计文档解释意图；证据文档记录一次已冻结运行。四者冲突时停止并记录，不自行猜测。

## 3. 代码与运行资产

| 路径 | 角色 | 注意事项 |
|---|---|---|
| `run_daily.py` | 每日统一入口 | 可触发数据、报表与三线流程；生产运行需已提交版本和源门禁 |
| `run_backfill.py` | 历史区间入口 | 会扩大数据访问范围，先读 runbook |
| `entry_point.sh` | 定时生产入口 | 固定从 HEAD 加载已提交 bootstrap，拒绝未提交入口 |
| `scripts/` | 生产、发布、研究、验收工具 | 约 270 个文件；通过 `TECHNICAL_INDEX.md` 找正式入口 |
| `tests/` | 离线与显式集成测试 | 约 145 个文件；默认先跑定向测试 |
| `schemas/` | 机器可读契约 | 约 39 个文件；版本不可静默覆盖 |
| `sql/` | DDL、迁移、对账、验收、回滚 | 写库前必须使用对应 runbook |
| `templates/` | 运行记录与输出模板 | 与 M6/A1/BC1 台账列保持同步 |
| `m6/`, `s26/`, `s27/` | 三条策略运行台账 | CSV 是用户数据；信号/计划多为忽略产物 |
| `reports/` | 报告、清单、冻结证据 | Git 忽略但不是临时垃圾；研究复现常依赖它 |
| `backups/` | 发布与恢复证据 | 禁止自动清理 |
| `archive/` | 旧工具 | 不属于正式调用链 |

## 4. 生产与数据发布资料

- 日常运行：`docs/OPERATIONS.md`、`docs/PIPELINE.md`。
- 四源采集与恢复：`LIMIT_EVENT_DATA_ACQUISITION_DESIGN.md`、各 `*_PUBLICATION_RUNBOOK.md`、
  `KPL_LIST_BACKFILL_RUNBOOK.md`、`LIMIT_LIST_D_BACKFILL_RUNBOOK.md`。
- 规范化事件：`LIMIT_EVENT_NORMALIZED_V1.md`、`LIMIT_EVENT_NORMALIZED_V1_DECISIONS.md`。
- 竞价与题材研究层：`STK_AUCTION_RESEARCH_V1.md`、`KPL_CONCEPT_CONS_RESEARCH_V1.md`。
- 生产数据库任何写操作：先找同名 prepare/backup/publish/verify/rollback 工具及 runbook；
  默认 dry-run、精确目标确认、事务原子发布和独立验收。

## 5. 策略资料

- 策略总账：`docs/STRATEGY_LINES.md`。
- 面向阅读者的规则说明：`docs/STRATEGY_SELECTION_PLAIN_LANGUAGE.md`。
- 路线与历史决策：`docs/STRATEGY_ROADMAP.md`、`BOARD_LADDER_SWEEP_DESIGN.md`。
- M6：`M6_FORWARD_SIM_DESIGN.md`、`M6_DAILY_SIGNAL.md`、`M6_RUN_DAILY_RUNBOOK.md`、
  `M6_DAILY_CHECKLIST.md`。
- A1 / S2-6：`S2_6_FORWARD_DESIGN.md`、`S2_6_RUN_DAILY_RUNBOOK.md`。
- BC1 / S2-7：`S2_7_FORWARD_DESIGN.md`、`S2_7_RUN_DAILY_RUNBOOK.md`。
- 执行口径：`STRATEGY_EXECUTION_BACKTEST.md`、`SUSPENSION_EXECUTION_MODEL.md`。
- 设计与证据成对阅读：`*_DESIGN.md` 说明预登记规则，`*_EVIDENCE.md` 说明实际结果；
  后续修订或否定证据优先于较早设计稿。

## 6. 当前研究链

当前未提交研究大致按以下依赖顺序阅读：

1. 历史身份与非 ST：`HISTORICAL_IDENTITY_REPLAY.md`、`IDENTITY_CORRECTIONS_V3_RESEARCH.md`、
   `NON_ST_UNIVERSE_RESEARCH.md`。
2. 事件解释：`EVENT_CASE_RESOLUTION_RESEARCH.md`、`MULTI_AXIS_EVENT_RESEARCH.md`、
   `EVENT_CONSUMER_ADOPTION_RESEARCH.md`。
3. 来源与目录：`SOURCE_COVERAGE_RESEARCH.md`、`SOURCE_LINEAGE_BRIDGE_RESEARCH.md`、
   `CATALOG_COVERAGE_RESEARCH.md`、`CATALOG_SCOPE_CLOSEOUT.md`。
4. 完整输入：`EXPANDED_WINDOW_RESEARCH.md`、`EXPANDED_WINDOW_INTEGRITY.md`、
   `FACTOR_SNAPSHOT_RESEARCH.md`、`ADJUSTMENT_OVERLAY_RESEARCH.md`、
   `ADJUSTMENT_VERSION_RESEARCH.md`。
5. 派生指标与策略敏感性：`PROMOTION_COHORT_RESEARCH.md`、
   `PROMOTION_DEPENDENCY_RESEARCH.md`、`NATIVE_FACTOR_SENSITIVITY_RESEARCH.md`。
6. 确定性与生产候选：`CONCEPT_DETERMINISM_RESEARCH.md`、`CONCEPT_PRODUCTION_PATCH.md`。

这些文档多数是“研究已验收但生产未放行”。进入收益或正式发布前必须查看 `TASKS.md`
和相应报告目录中的 admission/open-items 文件。

## 7. 资料状态判读

| 标签 | 含义 |
|---|---|
| 设计 / 草案 | 规则或方案，未证明已实现或执行 |
| 已实现 | 代码存在，不等于已真实运行 |
| dry-run / replay | 只读或离线结果，不等于生产发布 |
| 已验收 | 指定版本和指定输入通过检查，不自动推广到其他日期或当前代码 |
| research_only / preview | 禁止作为实盘、正式日报或收益认证 |
| published / production | 必须有计划、备份、发布收据、独立验收和可定位版本 |

## 8. Codex CLI 最短启动方式

```bash
cd /home/xin_1001/workspace/stock_data
codex
```

建议首条指令：

> 先读 AGENTS.md、docs/CODEX_CLI_HANDOFF.md、TASKS.md 和 docs/PROJECT_MAP.md。
> 只读审计当前工作树，按主题分组未提交修改并给出最小测试计划；不要提交、推送、写数据库或运行生产日报。

