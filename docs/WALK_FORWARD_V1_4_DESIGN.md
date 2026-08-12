# walk-forward v1.4 报告层设计（候选层 v1.4 的成交/回测报告）

> 状态：设计草案（随实现冻结）
> 上级契约：`docs/WALK_FORWARD_V1_REPORT_DESIGN.md`（v1 报告基线与回放契约）、
> `docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md` §6（v1.4 候选层输出资产与验收）、
> `docs/FIRST_BOARD_SCORING_V1_4_EVIDENCE.md`（候选层证据，2026-08-11）。
> 本层只读、不写生产库、不接入 `run_daily.py`；输入为 v1.4 候选冻结产物
> （`reports/first_board_scoring_v1_4_dry_run_20250116_20260728_eb33675d18ca_20260811_234011`，
> 提交 `eb33675`，manifest SHA-256 `06f6c5d5...eae1c`）+ `daily_price`/`index_daily`/
> `strategy_picks_versioned` 只读 SQL。

## 1. 定位与变更（vs walk-forward v1.2）

- 变更维度：**候选基线**从 v1（`449f626`，分数排序 top2）切换到 **v1.4**
  （`eb33675`，风险过滤 + 中性截断 top2）。执行层（v1.2 市场状态空仓
  `market_state_skip=["up"]`）、止损/熔断/双槽/成本参数、滚动窗口结构、分组口径、
  门禁 g1–g6 全部沿用 v1.2 冻结值，不调参。
- 语义变化：v1.4 候选的 `excluded` 已含过热/分散过滤结果，`is_top2` 为中性确定性
  截断（`amount_yi` 降序 + `ts_code` 升序，每日 ≤2，`is_signal=false`）。因此：
  - 母样本 = eligible_final（3,765，v1 为 6,139）；
  - 主账户 Top1 = 每日中性截断第 1 名（按成交额，非分数）；
  - **报告不再产出任何评分区分度指标**（v1.4 无评分）。
- v1/v1.1/v1.2/v1.3 冻结件与产物原样保留可回滚。

## 2. 输出契约（`schemas/walk_forward_v1_4.json`）

- `frozen_binding`：`candidate_builder_commit=eb33675...`、
  `candidates_manifest_sha256=06f6c5d5...`。
- `window`（60/20）、`execution`（同 v1.2，含 `market_state_skip=["up"]`）、
  `benchmarks`、`gates` 与 v1.2 一致。
- `pool_survey`：v1.2 列 + `filter_overheat` + `filter_dispersion`（候选过滤标志
  透传，母样本只对 eligible_final 有值）；`score_*`/`total_score` 为 v1 遗留列
  **仅作参照，不参与任何判定**。
- `rolling_windows`（v1.4 专用，去掉全部评分列）：
  `window_id/start_date/end_date/n_trading_days/n_eligible/n_top2/n_mother_executable/
  n_top1_executable/n_filter_overheat/n_filter_dispersion/n_filtered/mother_mean_net/
  mother_median_net/top2_mean_net/discrimination_gap/corr_amount_yi`。
  - `n_filter_overheat/n_filter_dispersion/n_filtered` = 窗口内全候选（含已过滤）
    的过滤行数，衡量过滤随时间的作用面；
  - `corr_amount_yi` = 窗口内 eligible_final 的 `amount_yi` 与母样本净收益
    **Spearman 相关**——中性截断键的无意选股检验（v1.3 诊断 amount_yi 为无证据，
    预期 ≈ 0；若窗口内显著非零则截断不再是中性，须登记为触发证据）。
- `trades/equity/gates/group_performance/survey_summary` 与 v1.2 同构
  （trades 保留 `total_score` 参照列）。

## 3. 复用与差异实现

- `scripts/walk_forward_v1_4.py`：复用 v1（`walk_forward.py`）撮合/熔断/门禁/基准/
  母样本函数 + v1.2（`walk_forward_v1_2.py`）`simulate_main_account`（市场状态空仓）；
  仅重写 `rolling_windows`（v1.4 口径）。v1/v1.2 模块未修改。
- `scripts/run_walk_forward_v1_4_dry_run.py`：沿用 v1.2 构建器，候选输入默认指向
  v1.4 产物；`BOOL_COLUMNS` 增加两个过滤标志；pool_survey 透传过滤列；滚动窗口
  改为新口径。输出 `reports/walk_forward_v1_4_report_<区间>_<提交>_<时间戳>/`。
- `scripts/verify_walk_forward_v1_4_dry_run.py`：沿用 v1.2 验收器框架；pool_survey
  检查去掉评分一致性（v1.4 无评分），新增过滤不变量（过滤行必被排除、原因含契约
  reason）；滚动窗口按新列复算；分组绩效的 `sh_cum20` 改为从 pool_survey 自身
  `sh_index_pct` 推导（v1.4 候选报告无 market_summary 产物，与构建器 index_daily
  口径同源）；候选清单不再要求 `scoring` 权重段。

## 4. 门禁与判定（沿用 g1–g6，v1.4 无评分故无 g-评分列）

- g1 成本后均值/中位 > 0、g2 最大回撤 ≤ 15%、g3 最差 10% 分位 > −6% 且收敛、
  g4 不依赖一字板、g5 非单一组贡献、g6 前向模拟人工记录。
- 预判（候选层证据，2026-08-11）：母样本 mean +0.58%（v1 +0.04%）、胜率 46.44%，
  但 median −0.55% 仍负；top2 579 笔 mean +1.06%（描述性）；g1/g2 需本层实测，
  g3 候选层 p10 收敛有限预判未过。本报告为成交/回测层实测证据，不冻结真实资金。

## 5. 输出资产与验收（沿用 §10.4 全套冻结件先例）

- 新契约 + 计算模块 + 只读构建器（无 `--apply`、只读事务）+ 独立验收器 +
  离线测试（模块/验收器约 40 项）+ 全量回归；
- 交集窗口 20250116–20260728 全区间 dry-run 与独立验收（7 文件逐行哈希、
  撮合/熔断/空仓不变量、滚动窗口、分组、门禁、audit 勾稽）；
- 对比证据文档（v1.4 vs v1/v1.2：过滤后母样本、中性 top2、市场状态空仓、门禁
  变化与归因）。

## 6. 边界

- 不写数据库、不接入 `run_daily.py`；本层只读消费 v1.4 候选冻结产物；
- 不因本报告结果回写候选与模拟成交；`corr_amount_yi` 非零只登记证据，不据此调参。
