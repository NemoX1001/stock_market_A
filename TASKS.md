# 当前任务台账

快照日期：2026-12-06（Asia/Shanghai）；STOCK-001 与 STOCK-001-R1 经 Owner 最终独立验收 PASS，STOCK-001 标记 DONE（owner_accepted=true）

本文件只记录仍需行动的事项。历史完成记录见 `PROJECT_STATUS.md`，资产详情见
`docs/TECHNICAL_INDEX.md`，本次工作树事实见 `docs/CODEX_CLI_HANDOFF.md`。

状态定义：`进行中`、`阻断`、`待决策`、`待验证`、`完成`、`关闭`。

## P0：先保护和固化当前成果

| 编号 | 状态 | 事项 | 完成条件 |
|---|---|---|---|
| P0-1 | 进行中 | 审查本次资料整理前已有的 154 个未提交条目（15 修改、139 新增；不含本次 7 个导航变更），按“生产补丁 / 研究契约与实现 / 测试 / 文档证据 / 运行台账数据”拆分 | 每组有差异说明、定向测试结果和明确的提交/不提交决定；不得丢失现有文件 |
| P0-2 | 待验证 | 固化 2026-11-01 题材确定性生产补丁 | 已有历史保存产物复核证据（`reports/concept_production_acceptance_20261101_v2/validation.json`：43 信号日 / 9 选择线 / 111 项测试，status=production_patch_accepted_saved_output_recheck，native_cli_executed=false）；该证据属历史保存产物复核，不能视为当前源码回归通过，也不能视为原生 CLI 执行验收通过；尚未完成当前源码回归与版本交付，不能直接跑正式日报 |
| P0-3 | 阻断 | 研究准入仍未放行 | 最新准入台账 `reports/research_admission_20261102_after_event_consumer`：original_items=18、resolved_lineage_annex=2、remaining_admission_items=16，strict_project_admission=false；逐项关闭，确定性一致不代表历史时点可用、策略有效或收益可计算 |
| P0-4 | 待验证 | 近期生产日报运行记录只读诊断（运行级 failed/partial、来源级 failed、未收尾 running 分层核对） | `reports/runs/` 共 246 份记录，按实际状态分层：运行级 failed 26 份（committed_pipeline 8 + daily 18）、运行级 partial 178 份、来源级 failed 90 份 daily 记录（至少 1 个来源 status=failed）、未收尾 running 19 份（finished_at 为空）；running 且结束时间为空不能证明对应进程仍在运行；2026-12-04 与 2026-12-05 各有一组近期失败（`committed_250d5f8e`/`daily_20261204_470c6637`、`committed_9cda3168`/`daily_20261204_5e7f5b00`，均 status=failed）；日期及具体状态以实际运行记录为准；不在此推断故障根因或当前生产健康，映射 STOCK-003 |

## P1：数据证据与研究闭环

| 编号 | 状态 | 事项 | 当前证据 / 下一动作 |
|---|---|---|---|
| P1-1 | 待验证 | 暖机复权与版本冲突闭环 | `reports/adjustment_version_20261029/REPORT.md` 已完成整段当前供应商复权版本研究与位置观察对拍（78 项测试）；旧库逐键供应商版本缺失、新旧因子语义兼容与历史时点可用性仍未认证；下一步三策略只读双情景回放，不把缺失复权默认 1 解释为已认证 |
| P1-2 | 待验证 | 两个题材目录与部分分区的正式边界 | 20260824 部分分区已正式发布并验收（`reports/partial_publication_20261102/REPORT.md`：418→2464 行，净增 2046 条，收据 batch 8ae6e838-74c8-4736-aad9-2746d7461480）；全市场历史题材目录完整性仍未认证（available_at NULL / quality unknown）；未获授权不得写库 |
| P1-3 | 待验证 | 来源链与完整因子输入闭包 | `reports/source_lineage_20261101_v3/REPORT.md` 已完成四组来源链分层追溯：两组 limit_list_d 正式来源闭合（resolved_in_new_annex）、两组 kpl_list 研究导入可精确重建但无正式发布批次（traced_pending_admission_policy），仍需研究导入准入政策；完整因子/行情快照与原始行哈希闭包继续 |
| P1-4 | 阻断 | 多属性事件模型是否采纳 | `reports/event_consumer_adoption_20261102/REPORT.md`：研究消费者 v1 已实现并经 43 信号日 / 9 选择线 / 48 项测试验证，三例状态为“研究消费者验证通过，待正式集成”；正式事件模型、日报与策略入口尚未切换；不得直接改生产归一化口径 |
| P1-5 | 待验证 | 扩展窗口完整隔离重算 | 在固定 20260817–20261022 窗口内完成输入闭包、边界与行序一致性测试；不缩窗、不跳日、不先看收益挑口径 |

## P1：执行模型与策略认证

| 编号 | 状态 | 事项 | 完成条件 |
|---|---|---|---|
| E1 | 阻断 | `portfolio_execution.py` 仍是 `research_only` | 已有三线历史信号适配器、输入快照与哈希、延期退出及停牌估值实现（`docs/SUSPENSION_EXECUTION_MODEL.md`）；尚未完成策略认证与完整回归；未知状态必须使结果不可用 |
| E2 | 阻断 | 三条主策略不可宣称实盘认证 | M6/A1/BC1 分别完成可执行历史重测和未触碰前向验证；旧 `trades.csv` 或预览收益不能代替真实成交证据 |
| E3 | 待验证 | 生产补丁后的正式日报重跑 | 仅在 P0-2/P0-3 关闭、代码已提交、源门禁齐全且用户明确授权后执行；使用 `entry_point.sh` / 对应 runbook 的已提交版本 |

## 待用户决策

| 编号 | 状态 | 决策 |
|---|---|---|
| D1 | 待决策 | 当前研究成果应拆成几个提交、是否推送远端，以及运行台账 CSV 是否与代码分开提交 |
| D2 | 已关闭 | 20260824 题材候选差额已正式发布（`reports/partial_publication_20261102`）；剩余待决策为全市场题材目录完整性认证，并入 P1-2 |
| D3 | 待决策 | 多属性事件模型通过完整输入闭包后，是否新开版本接入消费者，还是仅保留敏感性研究 |
| D4 | 待决策 | 历史文档中的旧“待拍板”是否仍有效。不得从旧设计稿批量复活；须按较新证据逐项核对后关闭或迁移到本表 |

## Phase 1 后续任务（STOCK 编号与既有台账映射）

STOCK-001 已实施并经 Owner 最终独立验收（PASS，DONE，owner_accepted=true）。其余任务沿用既有 P0/P1/E/D 编号承载，不重复建立：

| STOCK 编号 | 状态 | 负责人 | 映射与依赖 | 允许修改范围 | 禁止操作 | 验收标准 | GPT 审计 | Owner 授权 |
|---|---|---|---|---|---|---|---|---|
| STOCK-001 项目治理与任务台账校准 | DONE | DeepSeek | 依赖 Phase 0 只读审计基线 | 仅 `AGENTS.md`、`TASKS.md`、`PROJECT_STATUS.md`、`docs/CODEX_CLI_HANDOFF.md` | 业务/测试代码、策略口径、schema、六台账 CSV、历史报告、数据库、git 写操作 | 双模型职责登记、安全规则完整、台账与证据一致、未完成事项仍标记、HEAD/暂存区不变 | 是 | 是 · owner_accepted=true · 验收 PASS |
| STOCK-002 历史资产保护及证据索引 | 待开始 | DeepSeek | 承载 P0-1，依赖 STOCK-001 | 只读 + 文档索引 | 覆盖/移动/删除未提交成果、写库 | 未提交条目分组与证据索引、无资产丢失 | 是 | 否 |
| STOCK-003 生产日报失败只读诊断 | 待开始 | DeepSeek | 承载 P0-4，依赖 STOCK-001 | 只读诊断 | 写库、重跑日报、改业务代码 | 定位 failed/running 根因并输出诊断 | 是 | 否 |
| STOCK-004 当前源码定向回归测试 | 待开始 | DeepSeek | 承载 P0-2/E1 回归，依赖 STOCK-002/003 | 测试与修复代码（先确认提交单元） | 改策略口径/参数/指标、schema | 受影响测试定向通过并记录未覆盖 | 是 | 修复提交需 Owner 授权 |
| STOCK-005 历史修改交付单元拆分 | 待开始 | DeepSeek | 承载 P0-1/D1，依赖 STOCK-002/004 | 拆分方案文档 | 实际 git add/commit/push | 提交序列与不提交决定 | 是 | 提交/推送需 Owner 授权 |
| STOCK-006 Phase 1 独立验收 | 待开始 | GPT | 依赖 STOCK-001..005 | 只读审计 | 修改任何资产 | 独立审计报告，与工程结论分离 | 是（即本项） | 否 |

## 建议的下一次 Codex CLI 工作单

STOCK-001 与 STOCK-001-R1 已经 Owner 最终独立验收 PASS，STOCK-001 标记 DONE（owner_accepted=true）。
等待 STOCK-002-A 独立任务指令；在用户确认前不提交、不推送、不写数据库、不运行生产日报。

