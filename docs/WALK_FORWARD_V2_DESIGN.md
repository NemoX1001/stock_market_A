# walk-forward v2 报告层设计（v2 候选层的分层成交/回测报告，路线图 M5）

> 状态：设计草案（2026-08-14，待拍板）
> 上级契约：`docs/STRATEGY_ROADMAP.md`（M5、B2-D8/B2-D9 落点、O4/S-D2 退出链）、
> `docs/BOARD_LADDER_V2_DESIGN.md`（v2 候选层：三层连板池 + 题材联合特征）、
> `docs/BOARD_LADDER_V2_EVIDENCE.md`（v2 候选层证据，2026-08-12）、
> `docs/THEME_JOINT_DIAGNOSIS_V1_EVIDENCE.md`（M4 诊断证据：无 robust A 级正信号，
> 2026-08-14）、`docs/WALK_FORWARD_V1_4_DESIGN.md`（执行层冻结口径来源）。
> 本层只读（冻结 CSV + `daily_price`/`index_daily` 只读 SQL），不写生产库、不接入
> `run_daily.py`；报告通过门禁 ≠ 冻结真实资金（前向模拟 M6 仍不可少）。

## 1. 定位与变更（vs walk-forward v1.4）

- 变更维度：**候选基线**从 v1.4（单层首板池，`eb33675` 风险过滤 + 中性截断 top2）
  切换到 **v2 三层连板池**（`99cc8b8`，L1 首板 / L2 二板 / L3 三+四板合并，每层独立
  eligible 与独立 `is_top2` 中性截断）。执行层（v1.2 冻结）**全部沿用不调参**：
  `market_state_skip=["up"]`、止损 3%/滑点 0.5%、熔断 3 次/5 日、回撤熔断 12%/20 日、
  双槽、成本 20bp、买价 `d1_open` 代理 9:25 竞价、止损锚 `d1_open`、一字容忍 1%、
  公司行动连续容忍 0.5%、滚动窗口 60/20、门禁 g1–g6、指数基准三件套。
- 分层口径：**每层独立账户**（初始资金 1,000,000、双槽）独立撮合、独立净值、独立
  g1–g6 判定；层间并行只是回测便利，不代表真实资金三层同时满仓——真实资金层间
  配置留给前向模拟（M6）阶段再定，本层不冻结（登记边界）。
- M4 落点：H1–H4 题材联合诊断（2026-08-14）**无 robust A 级正信号**（L1 H3 主口径
  A 级但 v2_raw 敏感性 p=0.0996 证伪；L2 H4 弱方向 p=0.121）→ 本层主口径 =
  **中性基线**（每层 `is_top2`）；L1 H3 / L2 H4 作为**预登记描述性对照线**（只输出、
  不判门禁、不冻结资金配置）。

## 2. 输入与窗口

| 输入 | 来源 | 用途 |
|---|---|---|
| `candidates.csv.gz` | `reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038/` | 三层全候选（含 excluded/exclude_reasons/is_top2/rank_in_day）、题材联合字段、`d1_*` 竞价字段 |
| `market_summary.csv.gz` | 同上 | 逐日市场情绪与候选走查（`sh_index_pct` 等） |
| `daily_price`（只读 SQL） | 生产库 | D+1/D+2 OHLC 回放撮合、一字板判定（与 v1.4 同源口径） |
| `index_daily`（只读 SQL） | 生产库 | 市场状态（up/down 阈值 ±2%）与指数基准（000001.SH/399001.SZ/399006.SZ） |

- 窗口：D ∈ [20250116, 20260728]（v2 全区间 369 交易日）；撮合只对层内
  `excluded=False` 且 `is_top2=True` 的候选；D+1/D+2 缺行情 → 计入"不可撮合/不可
  评估"诊断，不补价、不伪造成交。
- 数据质量披露沿用 v1.4 §2.1：`stk_auction` 20250909–20260203 连续 97 个交易日
  SZ/BJ=0 回补期口径异常（`d1_auction_*` 标 missing、w5=0 不污染）；候选行 `d1_*`
  缺失一律"不可撮合"；`limit_details` 0 行（一字板判定只用事件层 `ll_first_time`）。

## 3. 对照线预登记（先于执行写入本设计，不在结果中事后挑线）

| 线 | 定义（层内每日撮合条件） | 依据（M4 证据） | 判定 |
|---|---|---|---|
| 中性基线（主） | `excluded=False` 且 `is_top2=True`（amount_yi 降序 + ts_code 升序，每日每层 ≤2） | v1.4 先例：截断键无信号 | g1–g6 主判据（每层独立） |
| L1 H3 描述线 | 中性基线之上，另要求 `max_is_top3_u_member=True`（theme_missing_split 语义，无题材数据视为不满足） | L1 H3 主口径 A 级（p=0.0035）但 v2_raw 敏感性 p=0.0996 不稳健 | 只描述（成交数/均值/净值/回撤），不判门禁 |
| L2 H4 描述线 | 中性基线之上，另要求 `0 <= height_gap <= 2` | L2 H4 主口径方向正但 p=0.121 弱 | 只描述，不判门禁 |

- 说明：H3/H4 均未过 robust A 级，故对照线不参与门禁、不冻结任何资金配置；若某
  描述线成交层意外显著，只作为 O3 换向 / 后续版本设计的参考输入，不构成当前版本
  的通过证据。

## 4. 输出契约（`schemas/walk_forward_v2.json`）

- `frozen_binding`：`candidate_builder_commit=99cc8b86122609149fbb7a96feb742f1094bb160`、
  `candidates_manifest_sha256=430742fc5bf52d5e414af1f3a3bffef0c47a72ea4039d32c9b45c90603eb5279`。
- `window`（60/20）、`execution`（同 v1.4 冻结值）、`gates`（同 v1.4）原样沿用。
- `benchmarks`：指数三件套保留；**去掉 `legacy_strategy_version`**（v2 无同源旧评分
  信号可锚，登记为 vs v1.4 的差异；v1.4 旧锚点资产原样保留可回滚）。
- `outputs`：
  - `pool_survey`：层内全候选（含 excluded），透传 v2 候选关键列 + 层 + 对照线
    标志（`h3_eligible`/`h4_eligible`，仅 eligible 且 top2 行有值）+ 母样本收益
    列（L1 沿用 `mother_net_return` 口径不可得时以 v2 `d1_pct_chg`/`d1_gap_pct`
    合成竞价净收益，见注）；母样本统计按层。
  - `survey_summary`：逐日（层 × 日）候选/eligible/top2/空仓日/市场状态。
  - `rolling_windows`（每层 60/20）：n_eligible/n_top2/n_executable/
    n_market_state_skipped/母样本 mean·median/top2 mean/discrimination_gap/
    `corr_amount_yi`（中性截断键无意识选股检验，预期 ≈ 0）。
  - `trades`（每层）：复用 v1.4 trades 列 + `layer` + `line`
    （baseline/h3/h4）+ 假设命中列（`h3_hit`/`h4_hit`）。
  - `equity`（每层 × 线）：独立净值序列（与 trades 同撮合引擎）。
  - `gates`（每层）：g1–g6 判定；L3 可成交 < 30 笔 → 只描述不判门禁。
  - `group_performance`（每层）：分组绩效（沿用 v1.4 口径）。
  - `hypothesis_lines`（新增）：每层 × 描述线统计表（线成交数/均值/中位/净值/
    最大回撤/命中率），供对照与 O3 参考。
- 注（L1 母样本收益）：v2 L1 eligible 与 v1.4 母样本不一一对应（v2 用事件层口径
  重建候选），本层 L1 母样本收益统一用 v2 `d1_pct_chg`/`d1_gap_pct` 合成
  D+1 竞价买入→收盘净收益（同 L2/L3 口径、扣 20bp），保证三层可比；不再引用
  v1.4 `pool_survey`（避免跨层口径混用）。

## 5. 门禁与判定（沿用 g1–g6，每层独立）

- g1 成本后均值/中位 > 0；g2 最大回撤 ≤ 15%；g3 最差 10% 分位 > −6% 且收敛；
  g4 不依赖一字板；g5 非单一组贡献；g6 前向模拟人工记录（本报告只到 g5，
  g6 预登记，不判定）。
- 每层独立判定；L3 可成交 < 30 笔 → 只输出描述性统计、不判门禁（路线图边界）。
- 预判（登记，2026-08-14）：M4 无 robust 正信号 + v1.4 先例（母样本 +0.58%、
  成交层 −0.98%）→ 中性基线预计重演"池好、成交负"；对照线仅描述；三层全不过
  → 按 O4/S-D2 终止"涨停竞价追涨"方向（转 O3 龙虎榜/资金流），不再开 v3 扩池。

## 6. 冻结件与验收流程

- 新契约 + 计算模块 `scripts/walk_forward_v2.py`（复用 v1.2/v1.4 撮合/熔断/净值/
  门禁函数，仅重写层化入口与对照线）+ 只读构建器
  `scripts/run_walk_forward_v2_dry_run.py` + 独立验收器
  `scripts/verify_walk_forward_v2_dry_run.py` + 单元测试。
- 流程：短区间（20250116–20250131，8 交易日）先行 → 全区间
  （20250116–20260728）→ 独立只读验收；工作树干净 + 报告提交哈希绑定；数据库
  写入 0（`transaction_read_only=on`）。
- 验收器独立复算：撮合/熔断/净值/门禁/对照线/滚动窗口/分组/逐行哈希/audit-manifest
  勾稽；与模块口径逐项对齐（沿用 theme_joint_diagnosis v1 验收器修复纪律）。

## 7. 与 O3 的衔接

- 本层完成后按建议顺序启动 **O3 探针**（龙虎榜游资席位/主力资金流信号诊断，
  纯离线探针、成本低）；若 M5 成交层负 → 正式宣判终止当前方向，O3 转为下一候选
  赛道；若任一层过门禁 → 冻结该层前向模拟配置（M6），O3 降为可选增强。
