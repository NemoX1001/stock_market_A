# 事件解释消费者 v1：研究采纳与策略影响

本版本把“盘中触及涨停后炸板”和“最终跌停收盘”作为两个可并存的事实。符合严格条件的记录，可在独立的研究观察层解除跨属性冲突；原始 limit_event_normalized_v1 行、来源声明和行哈希完整保留。

规则仅适用于：两来源均在、limit_list_d 为 Z、KPL 为炸板与跌停（可附竞价）、没有数值或时间异常，且配对的 daily/stk_limit 证据显示触及两个价格边界并跌停收盘。没有价格证据继续 UNKNOWN；来源缺失、真正相反的收盘声明、身份/ST 及其他独立问题继续阻断。

同一记录同时计入跌停收盘和炸板路径，统计存在交集，不能相加解释为互斥股票总数。也不能简单把原 Z 替换成 D，否则会丢掉炸板路径。价格边界相等仍不构成封单、成交或当时可用性证明。

## 实现

- schemas/research_event_consumer_adoption_v1.json：独立版本契约。
- scripts/research_event_consumer_adoption.py：证据校验、观察层、研究范围审计及原生市场统计绑定。
- scripts/replay_event_consumer_adoption.py：冻结代码和证据、全窗口对照及交易预填核验。
- tests/test_event_consumer_adoption.py：缺证据、异常、重复、身份绑定、原状态保护及顺序稳定性测试。

原生组装器通过独立函数全局字典绑定新统计消费者，不修改原模块全局状态。两版本使用相同的实际加载结果、题材输入、历史身份、价格/资金及 legacy 复权口径。涨停候选集合仍为原 U 集合；本次三例均为 Z，解除跨属性冲突不会将其升级为可买候选。

## 可复现研究

本轮输出目录：reports/event_consumer_adoption_20261102。其 frozen/plan.json 绑定完整代码指纹、来源指纹和运行库版本；frozen/execution_code 保留执行源码，frozen/ledgers 保留三线交易记录快照。

复验应保持 frozen/plan.json 所绑定的源码与运行环境，使用新的隔离输出目录：

~~~bash
venv/bin/python -B scripts/replay_event_consumer_adoption.py replay --bundle reports/event_consumer_adoption_20261102/frozen --output reports/event_consumer_adoption_recheck_NEW
~~~

首次 prepare 使用 reports/event_consumer_adoption_20261102/protected_files_before.json 保护快照。本入口固定了本轮主目录，另开完整实验需要另行版本化主目录和起点快照。不能覆盖封存材料，也不能手改代码指纹冒充同一次运行。

## 验收边界

本轮完整覆盖 44 个依赖日、43 个信号日、4315 条事件，比较 9 条选择线；三条主线为 M6 main_l1_f4、A1、BC1。核验原序和倒序，先证实旧消费者与既有确定性基线相符，再逐字段比较新消费者。

交易核验包括相同信号下的缺失/低于/等于/高于挂单价场景，以及与现有账本匹配记录的原生预填函数对照。已有账本观察值用于机械一致性检查，不代表它们的竞价来源、实际成交或收益已被认证。未匹配冻结选择范围的旧记录单列，不进行删除或改写。

完整结果以 reports/event_consumer_adoption_20261102/REPORT.md 和 validation.json 为准。本版本只完成研究消费者及影响验证；未切换生产事件模型、日报或策略入口，未写生产数据库或交易账本。strict_project_admission 与历史可得性认证继续为 false。后续正式接入须显式保留版本标记、独立阻断和新旧统计说明。
