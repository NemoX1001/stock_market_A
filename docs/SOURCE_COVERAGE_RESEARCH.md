# 双源覆盖差异研究与后续口径草案

## 当前结论

这是研究诊断，不是生产策略变更或回测准入豁免。

Tushare 的 [limit_list_d 官方说明](https://tushare.pro/document/2?doc_id=298)明确不提供 ST 股票统计。因此不能把每个 KPL-only 事件都等同于采集失败。另一方面，接口范围差异也不能成为直接清除 source_gap 的理由。

本轮覆盖 20260930、20261008、20261009 三个依赖日，共 270 个规范化股票日事件。18 个缺口均为 KPL-only，事件名称、历史名称区间一致；额外查询 [stock_st 历史日名单](https://tushare.pro/document/2?doc_id=397)，18 个也全部在相应名单中。本样本没有非 ST 缺口，也没有双源都有的 ST 事件。以上不代表其他日期同样如此。

## 为什么不能只删除候选 CSV 的坏行

规范化事件先参与炸板率等市场指标；KPL 原始事件先参与全市场涨停分母、题材涨停成员数和排名；BC1 再比较当日与前一交易日的题材份额。候选排除发生在这些计算之后。

因此排除某只股票作为交易候选，并不等于排除它对其他股票信号的影响。

## 已实现的诊断实验

`scripts/source_coverage_sensitivity.py` 仅接受独立 stock_research_* 数据库，事务为 repeatable-read/read-only，输出必须位于 reports 下且不能覆盖已有目录。

基线先完整复现历史身份修正后的六份信号。实验只移除历史名称证据一致、无事件冲突的 ST KPL-only 事件，并在当日、前日的规范化事件及 KPL 原始上下文同时移除。概念成分和平台 hot_num 不修改，全部策略指标重算。候选删除必须原本已 excluded，并保存原行审计。未知身份、非 ST、冲突和其他类型的缺口保留。

实验所有 CSV 为 preview=1，并重新计算行哈希；现有严格历史验收仍拒绝。没有修改正式信号、账本、数据源门禁、选择阈值，没有计算收益。计算复用冻结函数，基线复现和保存后的语义/哈希验收不应被描述成完全独立的第二套算法。

实验是缺口消融，不是通用非 ST 定义；在本样本中，它恰好与事件集合内的全部 ST 移除一致。

## 建议的下一阶段：版本化非 ST 事件口径

先定义独立研究契约，再实现；不要直接接入生产。

1. 逐交易日捕获完整 stock_st 名单，校验日期、行数上限、重复、空响应、来源和哈希；历史名称、事件名称或名单冲突时停用，不回退当前 stock_basic 名称。
2. 非 ST 规则应用于所有市场事件及前日依赖，不只处理有 source_gap 的股票。候选池规则继续独立冻结；不额外给 A1/BC1 添加首板或题材领涨条件。
3. 将结构性范围排除、真正源缺失、冲突分开记录。源事实不改写；范围排除保留完整审计。非 ST 集合内任何源缺口仍阻断。
4. 同步重算市场统计、题材分子/分母、排名、BC1 跨日份额；明确平台 hot_num 是外部原始热度，不伪称已去 ST。若要改变其定义，另立版本。
5. 先在完整研究窗口比较信号、阈值边界和依赖闭包，不根据收益选择口径，不跳过不利或缺失日期。固定规则、覆盖和执行证据通过后，才接入独立资金账本模拟。

历史接口现在返回的数据仍是事后重建，不证明当时实际可得；ST 名称证据不等同于交易所法律状态认证。两日名单稳定也不等同于策略有效或长期无影响。

## 复验

```bash
venv/bin/python scripts/source_coverage_sensitivity.py \
  --database stock_research_20261021_1008_1009 \
  --baseline reports/history_rebuild_20261021/identity_replay_20261022/validated_replay \
  --history reports/history_rebuild_20261021/coverage_identity_20261022/name_history.json \
  --output reports/history_rebuild_20261021/source_coverage_recheck_NEW
```

结果见 `reports/history_rebuild_20261021/source_coverage_20261022/REPORT.md`。原始 ST 名单交叉证据单独保存在 `stock_st_evidence_20261022`，未用它事后修改已导出的实验信号。
