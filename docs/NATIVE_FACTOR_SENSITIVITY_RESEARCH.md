# 三策略原生决策核心的因子敏感性研究

承接 `docs/ADJUSTMENT_VERSION_RESEARCH.md`，规范目录为
`reports/native_factor_sensitivity_20261029`。以目录内最终 `validation.json`、
`REPORT.md` 和 `NEXT_STEP.md` 为结论，运行中的部分 CSV 不能视为完成验收。

实现：`scripts/replay_native_strategy_factors.py`、
`scripts/research_strategy_inputs.py`、`scripts/research_strategy_sources.py`。
协议 `schemas/research_strategy_factor_sensitivity_v1.json`。
新增外部验收器仅位于实验目录，不改既有生产消费者或已封存研究。

固定 43 个信号日、2 套因子、9 条选择线和 5 种行序。全部 4315 条规范事件作为继承事实保留，
2601 个 U 股票日逐一旁路审计。原生候选可能因板高等规则不进入输出，不能把全部 U 的位置变化数
直接称为信号行变化数。所有研究输出 preview=1，准入持续阻断。

数据读取以严格 SQL allowlist 的内存适配器接到实际价格、位置、指数、概念和资金流 loader。
当前因子情景只读取完整新面板，逐窗检查最后61根依赖，禁止旧因子回退。
非因子输入在两情景中精确核对；同一行序内的题材计算共用一次原生结果，A线标记在各情景中
按原函数计算后供其五条纯选择函数复用。缓存只减少重复读取和纯计算，不改变规则。

执行完整原生决策核心：题材特征、M6三条选择线、A线五分支、BC1、原生fmt/行哈希及daily_log。
本阶段以已经验收的规范化事件为起点，没有重跑事件SQL和normalizer；不执行CLI、真实DB事务、
替代预览或发布。历史identity_map是现有显式研究覆盖，当前CLI原本并未传该参数。
本轮保留完整原生市场上下文，没有偷偷换成非ST研究上下文或确定性题材函数。

因子轴逐列比较原值、导出token、行哈希、实际入选和daily_log，位置三个字段及row_hash之外的变化
必须单列为不变性失败，不能删掉该日。原序、倒序和固定shuffle_0/1/2之间的原生漂移单独保存；
该轴只承诺比较信号CSV token/哈希和名单，不宣称全部中间收据行序不变。

原M6验收器没有完整覆盖main_l1_f4，本轮有独立L1/首封断言。M6本身不额外过滤一字板，
A/BC1则有显式一字板过滤；原生低位标签在位置未知时保留False兼容行为，未知性另行审计。
M6研究CSV统一fmt-token导出，不声称与原CLI直接to_csv的字节相同。

```bash
venv/bin/python -B scripts/replay_native_strategy_factors.py prepare --output reports/core_NEW/frozen
venv/bin/python -B scripts/replay_native_strategy_factors.py replay --bundle reports/core_NEW/frozen --output reports/core_NEW/replay
```

外部 `run_baseline_recheck.py` 对原序43日、两因子、九选择线再次执行，核对774份CSV和其余审计，
并保存格式化前的过滤条件。它只重验原序，不能描述成重复验证全部五种行序。
所有执行均禁用HTTP、数据库与socket；完整代码、契约和Python/pandas/NumPy版本都有冻结检查。

五个身份/事件问题、两组目录、四组来源链、五日晋级缺价以及历史可用性门禁继续保留。
原生晋级率仍按已观察分子除以全部前日首板；缺价行未补造，但数值率不完整，不能据此准入。
研究计数不是历史生产名单、订单或成交，不计算收益，不自动提交、推送或发布。

2026-11-01 后续进展：BC1 并列排序、题材成员热度汇总及 M6 main_l1_f4 验收覆盖已完成本地补丁验收，详见 docs/CONCEPT_PRODUCTION_PATCH.md。以上原实验目录继续保留原冻结语义；新补丁没有改写原实验或引入 current 因子。
