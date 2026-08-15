# walk-forward v3 设计（v2 三层池 + v1.4 已验证过滤，S-D2 预算内最后一轮前提扩展）

> 状态：已实现并独立验收（2026-08-15；报告 `08c5634` / 验收 `78cce3b`，结论
> **三层 g1/g2/g3 全不过 → 按 S-D2 转 O3**，证据见 `docs/WALK_FORWARD_V3_EVIDENCE.md`）
> 上级契约：`docs/STRATEGY_ROADMAP.md`（M5 退出链 O4/S-D2、前提探索预算）、
> `docs/WALK_FORWARD_V2_DESIGN.md` / `docs/WALK_FORWARD_V2_EVIDENCE.md`（M5：三层
> 门禁全不过）、`docs/BOARD_LADDER_V2_DESIGN.md`（v2 三层连板池）、
> `docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md` / `docs/WALK_FORWARD_V1_4_EVIDENCE.md`
> （过滤来源与归因）、`docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md`（竞价分先例）。
> 本层只读（冻结 CSV + `daily_price`/`index_daily` 只读 SQL），不写生产库、不接入
> `run_daily.py`；报告通过门禁 ≠ 冻结真实资金（M6 前向模拟仍不可少）。

## 1. 定位与证据基础

- **M5 失败点**：v2 三层池中性截断（层内 `amount_yi` top1）+ v1.2 执行纪律下三层
  g1/g2/g3/g5 全不过（可成交 202 笔均值全负）；母样本均值改善但成交层未承接。
- **v2 eligible 母样本**（D+1 竞价买 → D+1 收盘卖，扣 20bp；T+0 口径仅作相对排序
  研究，A 股不可直接执行）：整体 −0.34%（n=5,154）。
- **竞价排序信号预判（2026-08-15 离线，v2 冻结候选 CSV）**：按 `d1_gap_pct` /
  `d1_auction_amount` / `d1_auction_amount÷amount_yi`（竞价放量比）/ 温和高开分档，
  无正期望子集；`amount_yi` top1（L1 母样本 +0.15%）优于全部竞价信号截断
  （放量比 −0.56%、温和高开 −0.89%）。→ **v3 不把竞价升为排序键**（v1.1 先例：
  `score_auction` 唯一正分量 +0.0062，但门禁未改善；重复测试无信息增量）。
- **v1.4 过滤先例**：过热（`max_board_height≥7` 日级全天空仓）+ 分散
  （`broad_u_concept_count≥3` 行级剔除，缺失不填充）在 v1.4 首板池上把母样本
  mean −0.82% → +0.58%（归因见 `WALK_FORWARD_V1_4_EVIDENCE.md` §4，过滤改善池
  质量、不改善 top1 成交——那是在"无过滤的 v1 池 vs 过滤池"对照下成立）。
- **v3 前提**：把 v1.4 已验证过滤搬到 **v2 三层连板池**（机制明确、复用度最高、
  单变量纪律下只开"过滤"这一轴），主口径执行层沿用 v1.2 冻结不调参。

## 2. 离线预判（2026-08-15，v2 冻结候选 CSV，母样本 T+0 口径）

| 口径 | 全部 eligible | v1.4 过滤后 |
|---|---|---|
| eligible | 6,085（L1=5,270 L2=614 L3=201） | 3,740（L1=3,220 L2=402 L3=118），保留 61.5% |
| 过热日（`max_board_height≥7`）空仓 | — | 75 日（交易日 366 → 291） |
| 分散剔除（`broad_u_concept_count≥3`，缺失不填充） | — | eligible 内 1,270 行 |
| 母样本均值 | L1 −0.34% / L2 −0.53% / L3 +0.17% | **L1 −0.14% / L2 −0.18% / L3 +0.44%** |
| 过滤后 `amount_yi` top1 母样本 | — | **L1 +0.10%（胜率 50.6%）/ L2 +0.09%（47.3%）/ L3 +0.29%（52.3%）**，p10 −5.95% / −6.18% / −7.22% |

- **诚实边界**：母样本为 D+1 收盘卖出（T+0），A 股 T+1 不可执行；正期望必须以
  walk-forward 实测（D+2 出口、止损/熔断/双槽/成本）为准，预判只支持"过滤改善池
  质量"这一相对结论。L3 样本薄（过滤后 top1 仅 88 日，门禁判定需 ≥30 笔可成交，
  可能只描述）。

## 3. 前提扩展（vs M5）

| 维度 | M5（已验收） | v3 主口径（V3-A） | 依据 |
|---|---|---|---|
| 候选池 | v2 三层（`99cc8b8`） | 不变（冻结） | 冻结资产 |
| 过滤 | 无（仅池硬条件） | + 过热日空仓 + 分散剔除（语义同 v1.4） | v1.4 实证 +0.58% |
| 排序/截断 | 层内 `amount_yi` top2 → top1 | 不变 | M5 已确认中性截断 |
| 执行 | v1.2 冻结（D+2 收盘卖、止损 3%/滑点 0.5%、熔断、双槽、成本 20bp） | 不变 | 冻结参数 |
| 对照线 | L1 H3 / L2 H4（题材，已测无 robust A） | M5 无过滤基线 + D+2 开盘卖出（V3-B，描述性） | 归因过滤 / 测试出口 |

## 4. 对照线预登记（先于执行写入，不在结果中事后挑线）

| 线 | 定义 | 判定 |
|---|---|---|
| v3 主口径 | v2 池 + 过滤 + `amount_yi` top1 + v1.2 执行（D+2 收盘卖） | g1–g6 主判据（每层独立） |
| M5 基线对照 | v2 池无过滤 + `amount_yi` top1 + v1.2 执行 | 只对照（数字已验收，不重跑） |
| D+2 开盘卖 | v2 池 + 过滤 + `amount_yi` top1，执行仅出口改 D+2 开盘（T+1 合规） | 只描述（V3-B），不判门禁 |

- D+2 开盘卖假设：M5 母样本（D+1 收盘口径）转正而执行（D+2 收盘）全负，推断亏损
  主要来自 D+2 持有；D+2 开盘卖出（T+1 合规）是唯一未测的出口前提。仅作描述性
  对照，不冻结资金配置；若意外显著只作后续版本设计参考。
- 一行一字跌停/无价顺延语义沿用 v1 冻结（`held_over_no_price` /
  `d2_one_word_limit_down`）；D+2 开盘出口在 D+2 一字跌停时同样顺延。

## 5. 工具链（复用优先，最小新增）

- 复用：`schemas/walk_forward_v2.json` 的 window/execution/gates 参数；
  `scripts/walk_forward_v2.py` 的 `line_candidates`/`simulate_line`/
  `rolling_windows`/`compute_gates_v2`/`hypothesis_lines_stats`（只读引用，
  不修改 v2 冻结语义）；M5 构建器骨架（只读事务 + 三表 SQL + 8 张输出）。
- 新增：`schemas/walk_forward_v3.json`（frozen_binding 绑 v2 候选 `99cc8b8` +
  manifest `430742fc...b5279`；新增 `filters.v1_4` 与 `control_lines.d2_open_exit`
  开关）+ `scripts/run_walk_forward_v3_dry_run.py`（过滤参数 + D+2 开盘出口对照线）
  + `scripts/verify_walk_forward_v3_dry_run.py`（独立复算）+ 离线测试。
- 过滤实现：过热 = 日级空仓（当日市场 `max_board_height≥7` 无候选）；分散 = 行级
  剔除（`broad_u_concept_count≥3`，缺失不填充）——与 v1.4 完全一致。
- D+2 开盘出口：v3 模块内独立实现主循环（复用 `one_word_limit_down`/`_trade_record`/
  `next_n_days`/`has_prices`/`_adj_factor` 等共享函数），不改动 v1 冻结引擎；
  卖出价 = D+2 `open × adj`，止损/熔断/双槽/成本与 v1.2 一致。

## 6. 门禁与退出（同 M5）

- 每层独立 g1–g6（主口径）；任一层全过 → 冻结该层前向模拟配置（M6，≥40 交易日、
  ≥30 笔可成交、人工 9:25 竞价记录）。
- **三层全不过 → 按 S-D2 终止连板/竞价赛道，转 O3（龙虎榜/资金流维度）或换策略
  类型，不再开 v4**。v3 是前提探索预算内最后一轮，边界先写明、不事后追加。

## 7. 待拍板登记（2026-08-15）

| 编号 | 决策点 | 建议 | 状态 |
|---|---|---|---|
| V3-A | 主口径 = v2 池 + v1.4 过滤 + 中性截断 + v1.2 执行 | 接受（过滤是唯一有 v1.4 实证的前提轴） | ✅ 已拍板 A |
| V3-B | D+2 开盘卖出纳入描述性对照线（T+1 合规，不判门禁） | 接受（针对 M5 亏损来源，仅对照） | ✅ 已拍板 A |

## 8. 执行计划

1. 实现 v3 冻结件（契约/模块/构建器/验收器/离线测试）→ 短区间 dry-run（8 交易日）。
2. 全区间 dry-run → 独立只读验收 → `docs/WALK_FORWARD_V3_EVIDENCE.md`。
3. 结论：任一层全过 → 冻结该层前向模拟配置；三层全不过 → 按 S-D2 转 O3。
