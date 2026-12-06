# 固定窗口完整因子原始输入研究

接续 20261027 目录覆盖复核，保留 20260817–20261022 的 43 个信号日及 44 个前日依赖。
仅捕获和审计事实，未改变 M6 main_l1_f4、A1、BC1 阈值、事件/身份规则或生产数据。

实现：`scripts/capture_factor_snapshot.py`、`scripts/research_factor_snapshot.py`，
契约 `schemas/research_factor_snapshot_v1.json`，反例测试 `tests/test_research_factor_snapshot.py`。

预先冻结原始 4315 条事件中的 1737 个观察代码（包括 ST 与阻塞个案）和 98 组查询来源/键。
原始因子保存为 PostgreSQL JSON 文本的 gzip 文件，保留原始 null，不套用消费者默认值。
旧事件/身份/ST/晋级率/目录证据以逐文件哈希引用继承，需与新目录一并保留。

```bash
venv/bin/python scripts/capture_factor_snapshot.py prepare --output reports/factor_NEW/frozen
venv/bin/python scripts/capture_factor_snapshot.py capture --bundle reports/factor_NEW/frozen --output reports/factor_NEW/capture
venv/bin/python scripts/capture_factor_snapshot.py replay --bundle reports/factor_NEW/frozen --capture reports/factor_NEW/capture --output reports/factor_NEW/replay
```

输出目录必须新建；数据库快照中断后不跨事务续填，保留失败证据并另起新快照。
每库使用固定身份、只读可重复读事务，禁止按数据完整程度切库。生产库承担原因子输入；
10 月 8、9 日保留既有独立研究库原始源和晋级率来源，并另存两库价格以对拍，不混拼。

## 2026-10-28 验收

规范产物 `reports/factor_snapshot_20261028` 保存 1,249,382 条不同类型原始记录，
压缩约 80.6 MiB。98 份查询收据、两轮离线输出哈希及显式断网/禁 DB 复验均通过；42 项测试通过。
43 日指数暖机及 U 事件当日行情齐全，2021 条旧队列价格连板不变，5 个缺价键仍缺失。

新发现暖机复权问题：2601 个 U 事件股票日中，2585 个位置窗口至少有一个复权 null，
涉及 1300 只股票、去重 38978 个所需键，集中在 20260324–20260727 的 79 个日期。
窗口内 74201 条位置原始行复权均非空，问题主要在窗口前暖机。另 16 个窗口观测历史少于 61 根，
仍按旧规则保持不可计算，不补造价格。大单资金没有单边缺失；两个真实零额分母保持未知。

现有位置函数缺复权时用 1，且标注位置字段为观察用途；不能据此宣称所有选股决策有误。
下一步按规范目录内 `NEXT_STEP.md` 补研究版暖机复权证据并并列复验位置观察字段。
目录、来源链、原事件及历史可用性门禁继续保留，不生成收益或自动发布。研究文件未提交/推送。
