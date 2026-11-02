# 已有部分分区：发布与回滚流程

2026-11-01 完成实现及验收。入口 scripts/manage_kpl_concept_partition.py，核心 scripts/kpl_concept_partition_workflow.py。
原首发入口默认行为保留；共享插入函数只增加可选的来源和质量扩展，并拒绝覆盖保留字段。

## 行为与保护

仅处理一个非空目标日。候选必须严格包含全部已有业务键，且共同字段完全相同。
来源限定为已验收的有界题材审阅包，生成规范化候选 bundle，不冒称原始下载 CSV 或独立目录认证。
计划绑定原始行所有列、旧分区、关联旧批次、关系 OID、代码和候选指纹。

发布在同一事务内取得来源发布锁及三表写互斥锁，复核完整旧快照，替换当天 raw 行，并写新批次、分区。
旧批次和旧分区保留为历史；新台账记录接管关系与旧快照，分区链接旧分区哈希。
独立验收业务值、行哈希、抓取时间、运行/分区元数据和旧控制历史。

回滚只移除新批次，恢复原 raw 行全部列，包括三个时间戳、源哈希和 run_id。
恢复后完整快照必须相同；共享旧批次的其他日期保留。
内部保存点确保删除后、插入后或回滚中途失败不会留下半成品，即使调用方随后提交外层事务。

默认发布和回滚均撤销整个事务。应用需精确确认目标、日期/行数或批次 ID。
提交前持久化 commit_prepared 收据，提交后更新状态；若中间中断，
verify --recover-receipt 先验证真实库态再恢复收据。dry-run 收据不能冒作已提交收据。

## 验收

27 项测试通过：18 项新测试（其中 15 项为 PostgreSQL 临时表演练）和 9 项原首发工具回归。
临时表使用实际 418 行原数据和 2464 行候选，克隆真实约束并添加外键，加入跨日哨兵与共享旧批次。
完整链 418 → 2464 → 418；正式 public 分区的完整指纹前后相同。

覆盖写入中断、回滚中断、同样行数下的业务/元数据漂移、备份与候选篡改、
新批次额外跨日行、错误源行哈希、重复操作、待更新收据核验及 dirty-code 拒绝。
临时表演练需显式 RUN_PG_TEMP_INTEGRATION=1；与旧离线测试分进程运行，避免其虚拟 DB 配置相互影响。

## 初次演练的分区与备份（2026-11-01）

正式 20260824 仍为 418 行，本轮没有正式写入。
只读计划：reports/concept_partial_workflow_20261101/production_review/plan.json。
完整备份：backups/concept_partition_20260824_20261101/manifest.json。
候选为 2464 行，净补 2046 条成员关系。

初次演练时计划为 draft_dirty_code，publication_ready=false。
写入口沿用固定代码版本要求：从干净提交准备计划、当前提交相同、资产哈希一致。
当时存在未提交代码，因此仅生成审阅计划与完整备份。正式发布前需固定版本后重新 prepare/backup；
不能手动修改 draft 标记冒充可发布计划。

## 使用

在项目根目录执行；每次使用全新的计划、备份和收据路径：

~~~bash
venv/bin/python scripts/manage_kpl_concept_partition.py prepare --database stock_db --date 20260824 --review-root reports/catalog_scope_closeout_20261101 --output reports/partial_NEW
venv/bin/python scripts/manage_kpl_concept_partition.py backup --plan reports/partial_NEW/plan.json --output backups/partial_NEW
venv/bin/python scripts/manage_kpl_concept_partition.py publish --plan reports/partial_NEW/plan.json --backup backups/partial_NEW/manifest.json --receipt reports/partial_NEW_dry_run.json
~~~

不带 --apply 会回滚。正式应用另加 --apply --confirm-target stock_db --confirm-date 20260824 --confirm-rows 2464，
并使用新的收据路径。随后 verify --receipt 发布收据。
回滚用 rollback --receipt 发布收据 --rollback-receipt 新回滚收据，默认仍撤销事务；
实际恢复另加 --apply --confirm-target stock_db --confirm-run-id 精确批次。
恢复后用 verify --receipt 原发布收据 --rollback-receipt 回滚收据核对原快照。

目录完整性、历史可得性和策略研究门禁均未被改为通过。

## 2026-11-02 独立执行支持

发布输入验证已独立为 concept_publication_inputs.py，不再依赖研究运行器。可在固定提交的干净代码目录执行，将审阅包、输出计划、备份和收据参数指定为原工作区的绝对路径；原工作区的研究草稿及账本不必合并到本次提交。

执行记录单独保存在 reports/partial_publication_20261102，以该目录实际收据和最终验收为准。保留干净执行目录，以便后续使用相同提交与资产指纹进行验收、收据恢复和回滚。
