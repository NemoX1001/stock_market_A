# STOCK-005-A 研究成果本地版本固化记录

固化日期：2026-12-07（Asia/Shanghai）

## 1. 保护策略调整（Owner 决策）

Owner 决定停止全量备份工具迭代，改用分层保护方案：

- 版本管理：以 Git 分支与提交固化研究源码、契约、测试与文档快照。
- 数据库原生备份：数据库保护沿用既有 PostgreSQL 原生备份路径，不复制 dump 进入本交付。
- 精选研究资产归档：仅归档接手前已有的 161 项未提交研究成果，不纳入运行时产物。

本交付目录是独立只读快照，不对原生产目录 `stock_data` 做任何写入。

## 2. 交付结构

- 独立对象库：`git clone --no-local --single-branch --branch main` 创建，未复制 `.git`。
- 研究分支：`research/stock-005-freeze-20261207`（包含 Commit 1 与 Commit 2）。
- 台账分支：`archive/ledgers-20261207`（在 Commit 1/2 基础上追加 Commit 3，不进入研究分支待推送历史）。
- 资产索引：`docs/ASSET_MANIFEST_20261207.txt`，按 Phase 0 审计 G01–G14 分类，列 SHA256、提交编号与路径。

三个本地提交：

| 提交 | 内容 | 分支 |
|---|---|---|
| Commit 1 | 7 份治理与导航文件（G01，逐项哈希一致）+ `.gitignore` 安全规则 + 本记录 + 资产清单 | research |
| Commit 2 | 148 份研究脚本、测试、契约、文档及人工研究 JSON（G03–G14） | research |
| Commit 3 | 6 份运行台账 CSV（G02） | archive/ledgers-20261207 |

## 3. 边界声明

- Commit 1 与 Commit 2 仅为研究资产快照，不代表策略有效、研究准入通过或允许生产发布。
- 保留原始研究状态，不修改研究结论；本记录与资产清单为交付目录新增治理资产，非研究结论变更。
- 161 项文件按 SHA256 与生产工作树逐项一致；未提交的 `.env`、`venv/`、`backups/`、
  `reports/`、`*.log`、`*.xlsx`、批量供应商数据及嵌套仓库未纳入交付。

## 4. 凭证与数据风险

- 真实 `.env` 未纳入；`.env.example` 保留并继续被跟踪。
- 可达历史（main，306 个提交）经扫描未发现 AWS 凭证模式命中。
- 161 项拟提交文件经扫描未发现凭证模式命中。
- 生产对象库中不可达 blob `a22bd15ce39f4a4ade68bf6e42854b0318992f9f`
  为含 ACCESS_KEY/SECRET_KEY 的 boto3 脚本，未进入本交付副本（`git cat-file` 无法解析，交付 `fsck --unreachable` 为空）。
- 该旧 AWS 凭证的撤销状态待 Owner 确认；本任务不读取、不输出、不复制其值。

## 5. 与 Phase 0 审计报告的衔接

- 审计报告原始路径 `/home/xin_1001/workspace/stock_audit/stock_data_phase0_audit_20261206.txt`
  在 workspace 内不存在；实际在 `/mnt/c/Users/41586/Downloads/stock_data_phase0_audit_20261206.txt` 找到并使用。
- G01–G14 分组数量与审计报告一致（7/6/10/16/10/20/16/6/10/13/13/16/12/6，合计 161）。

## 6. 后续 GitHub 首次推送需 Owner 确认

见交付结果的第 7 项；本阶段不执行 push。
