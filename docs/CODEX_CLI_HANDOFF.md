# Codex CLI 交接说明

交接时间：2026-12-05（Asia/Shanghai）；2026-12-06 完成 STOCK-001 治理校准、STOCK-001-R1 四项审计问题修正，并经 Owner 最终独立验收 PASS

## 2026-12-06 STOCK-001 治理校准

- 双模型协作职责已登记到 `AGENTS.md`；`TASKS.md` 已按实际证据校准并登记 Phase 1 后续任务（STOCK-001..006）。
- 本轮只读复核工作树与六份优先证据，冲突以实际证据为准。
- DeepSeek 工程方声明本轮仅修改 `AGENTS.md`、`TASKS.md`、`PROJECT_STATUS.md`、`docs/CODEX_CLI_HANDOFF.md`；GPT 独立确认 HEAD、暂存区与 Git 状态路径集合不变。缺少 STOCK-001 实施前的逐文件快照及哈希，不能独立证明全部历史脏文件内容不变；不得补造历史证明；STOCK-002 建立的哈希清单只能作为此后变更的保护基线，不能反向证明历史。
- 工作树基线未变：main / HEAD `826f8a38a4e6af6b832fa56701aa4ba248dc5a3a`，18 已跟踪修改、143 未跟踪、暂存区空、无远端。
- 2026-12-06 完成 STOCK-001-R1 四项审计问题修正；Owner 最终独立验收结果为 PASS，STOCK-001 标记 DONE（owner_accepted=true）；详见 `TASKS.md` 与 `PROJECT_STATUS.md`。
- 最终验收不改变剩余证据限制：无 STOCK-001 实施前逐文件哈希、题材确定性生产补丁仅历史保存产物复核（native_cli_executed=false）、研究准入 16 项待办仍阻断、执行模型与三条策略仍为 research_only。下一步等待 STOCK-002-A 独立任务指令。

## 当前仓库快照

- 工作目录：`/home/xin_1001/workspace/stock_data`
- 分支：`main`
- 当前 HEAD：`826f8a3`（2026-11-02，`fix: support atomic replacement of partial concept partitions`）
- 资料整理前工作树：15 个已跟踪修改、139 个未跟踪文件，共 154 个既有未提交条目。
- 资料整理后工作树：18 个已跟踪修改、143 个未跟踪文件，共 161 个当前完整未提交条目；
  新增的 7 个差异正是下节列出的四份入口和三份导航更新。
- 已跟踪差异规模（排除 README.md、PROJECT_STATUS.md、docs/TECHNICAL_INDEX.md 三份导航修改后）：
  15 个文件，209 行新增、39 行删除。
- 资产保护范围必须覆盖全部 161 项，以及必要的 Git 忽略研究资产；不得因未跟踪而视为可删除。
- 仓库根目录在本次整理前没有 `AGENTS.md`。

这些未提交内容不是本次整理生成的临时文件。它们包括 2026-10 至 2026-11 的历史身份、
非 ST 范围、事件解释、题材目录、完整因子、复权、来源链、确定性生产补丁、测试，
以及 M6/A1/BC1 运行台账更新。接手时必须保留。

## 本次新增的交接层

- `AGENTS.md`：Codex CLI 仓库级规则。
- `TASKS.md`：当前任务与阻断台账。
- `docs/PROJECT_MAP.md`：资料导航和状态解释。
- 本文件：工作树与接手快照。
- `README.md`、`PROJECT_STATUS.md`、`docs/TECHNICAL_INDEX.md`：增加上述入口链接。

本次没有移动原文件、清理报告、修改数据库、运行采集、发送外部请求、提交或推送。

## 当前最重要的事实

1. 题材确定性生产补丁已有 43 信号日 / 9 选择线的历史保存产物复核证据
   （status=production_patch_accepted_saved_output_recheck、native_cli_executed=false），
   但尚未提交、推送或重跑正式日报，也不能视为当前源码回归或原生 CLI 执行验收通过；
   严格历史门禁仍阻断。见 `docs/CONCEPT_DETERMINISM_RESEARCH.md` 与
   `docs/CONCEPT_PRODUCTION_PATCH.md`。
2. 当前执行引擎及三线历史结论仍有 `research_only` 边界。数据完整或离线重放一致不等于
   可成交收益或实盘认证。见 `docs/PROJECT_RESEARCH_20261009.md` 与
   `docs/SUSPENSION_EXECUTION_MODEL.md`。
3. 固定 43 日窗口已有目录覆盖、完整因子快照、复权和来源链研究，但仍需按 admission 清单
   关闭历史时点、缺源、版本和消费者接入问题；不能先算收益再选择口径。
4. `PROJECT_STATUS.md` 最上方原更新时间停在 2026-09-24，正文含大量后续历史；本次已加
   2026-12-05 导航说明。当前行动以 `TASKS.md` 为准。

## 第一次 CLI 会话建议

先只读核对工作树与基线，不立即执行测试或提交：

```bash
cd /home/xin_1001/workspace/stock_data
git rev-parse --abbrev-ref HEAD
git rev-parse HEAD
git status --short
git diff --stat
```

预期基线：main / HEAD `826f8a38a4e6af6b832fa56701aa4ba248dc5a3a`、18 个已跟踪修改、
143 个未跟踪文件、暂存区空。不要一开始运行 pytest 或 `run_daily.py`：测试是 STOCK-004
的定向回归工作，`run_daily.py` 是业务入口，二者都不是启动即执行的默认动作。也不要把整个
`reports/` 当作可再生缓存；多项研究重放依赖其中冻结的 bundle、manifest、哈希和
open-items 清单。

## 推荐的首个任务

按 `TASKS.md` Phase 1 的 STOCK 顺序推进，不得跳过资产保护直接测试或提交：

1. STOCK-002 历史资产保护及证据索引（承载 P0-1）：只读盘点全部 161 项未提交条目并分组、建立哈希保护基线。
2. STOCK-003 生产日报只读诊断（承载 P0-4）：只读定位运行级 failed/partial、来源级 failed、未收尾 running，不写库、不重跑。
3. STOCK-004 当前源码定向回归（承载 P0-2/E1）：先确认提交单元，再跑受影响测试并记录覆盖范围。
4. STOCK-005 交付单元拆分（承载 P0-1/D1）：给出提交序列与不提交决定。
5. STOCK-006 独立验收：由 GPT 独立审计，与工程结论分离。

在用户确认前，不执行 `git add/commit/push`，不写数据库，不发布分区，不运行生产日报。

## 环境与秘密

- Python 依赖：`requirements.txt`；测试依赖：`requirements-dev.txt`。
- 配置模板：`.env.example`；真实 `.env` 已忽略，禁止显示或提交。
- 主要变量：`TUSHARE_TOKEN`、`STOCK_DB_URL`。
- 时区：`Asia/Shanghai`。
- 网络、数据库集成、恢复演练和生产发布均需按任务显式授权，不属于默认离线测试。

## 交接完成判据

当下一位 Codex 能从四个入口准确回答以下问题时，资料接手完成：

- 正式入口、研究入口和旧归档分别在哪里？
- 当前哪些结果只是研究，哪些已生产发布？
- 当前阻断是什么，下一项安全工作是什么？
- 哪些文件是用户未提交成果，为什么不能清理？
- 修改代码后应跑什么测试、同步哪些文档、何时才允许写库或发布？

