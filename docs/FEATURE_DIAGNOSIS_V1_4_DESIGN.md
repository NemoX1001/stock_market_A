# 特征诊断 v1.4（在 v1.4 过滤后母样本上重跑 v1.3 单特征可预测性诊断）设计草案

> 状态：设计草案（随实现冻结）
> 上级契约：`docs/FIRST_BOARD_SCORING_V1_3_DESIGN.md`（v1.3 诊断方法与判定规则）、
> `docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md` §6（v1.4 候选层）、
> `docs/FIRST_BOARD_SCORING_V1_4_EVIDENCE.md`（候选层证据，2026-08-11）、
> `docs/WALK_FORWARD_V1_4_EVIDENCE.md`（报告层证据，2026-08-12：g1–g3 未过 + g5
> 首次失败 → 按 §10 触发，下一迭代回到信号侧）。
> 本层只读、不写生产库、不接入 `run_daily.py`。

## 1. 定位与动机

- v1.3 诊断（`feature_diagnosis_v1.json`，输入 v1 池 5,987 笔）给出 A 级 2 =
  `max_board_height`（z −3.258）与 `broad_u_concept_count`（z −2.126），方向均负，
  据此落地 v1.4 风险过滤 + 中性截断。walk-forward v1.4 报告层实测（2026-08-12）：
  母样本质量改善（mean +0.58% / median −0.55% / p10 −8.11%）但 top1 成交层
  g1–g3 未过、g5 首次失败——**过滤改变了样本构成，特征-收益关系可能已变**。
- 本版在 v1.4 过滤后的母样本（eligible_final 3,765，剔除过热/分散 2,374 行）上
  用 v1.3 **完全相同的 24 特征、窗口、分档与判定规则**重跑诊断，回答两个问题：
  1. 过滤后剩余 22 个非过滤特征是否出现新的可预测性信号（v1.3 在 v1 池上判定
     16 个无证据——样本改变后可能不同）；
  2. 4 个评分参照列（`score_event`/`score_theme`/`score_fund`/`score_market` +
     `total_score` 基准）在过滤后是否仍无区分度（v1.4 不产出评分，只作遗留参照）。

## 2. 输入资产（冻结绑定）

- 输入：`reports/walk_forward_v1_4_report_20250116_20260728_d8aac16fa23f_20260812_092947/`
  `pool_survey.csv.gz`（19,619 行全事件，eligible_final 3,765 行有母样本收益，
  3,678 行可成交口径非空；与 v1.3 输入同为 walk-forward 报告 pool_survey 全列，
  含 `mother_net_return`、`excluded` 及全部 24 特征列）。
- `frozen_binding`：`input_report_commit=d8aac16...`、
  `input_report_manifest_sha256=3eb579d2...d56e`、
  `input_pool_survey_sha256=c3d470ce...d1a9`、
  `candidate_builder_commit=eb33675...`（v1.4 候选冻结件）。

## 3. 口径复用（与 v1.3 完全一致，不调参）

- 特征清单：v1.3 相同 24 个（19 原始 + 4 分项分 + `total_score` 基准；`is_bool`=
  `max_is_top3_u_member`），决策时点/分组与 v1.3 相同。
- 窗口：W=60 / H=20 / min_window_n=30；分档：tercile / min_n_per_bucket=10；
  IC：Spearman 主 / Pearson 辅 / z≈IC×√(n−3) / min_n=3。
- 判定规则：A 级 = |z|≥2 且同号窗≥60% 且有效窗≥10 且分档方向一致 且缺失<50%；
  B 级 = z 过且（同号窗达标 或 分档方向一致）但不满足 A 级全部；其余无证据。
- 输出：`feature_ic.csv.gz`（24 行）+ `feature_buckets.csv.gz` +
  `window_ic.csv.gz` + audit/manifest，模式 `feature_diagnosis_v1_4_report`。

## 4. 已知截断（与 v1.3 直接对比的边界）

- v1.3 A 级两特征已被 v1.4 过滤消耗：eligible_final 中 `max_board_height` 截断
  ≤6、`broad_u_concept_count` 截断 ≤2，其 IC/分档不再可比——重跑中如两特征无信号
  仅记录"过滤消耗"，不作为"信号消失"或反向证据。
- 其余 22 特征无截断，可直接对比 v1.3（v1 池）→ v1.4（过滤池）的 IC 符号、
  幅度与等级迁移；`d1_gap_pct`/`d1_auction_amount` 仍为 pre_open 决策时点、受 D6
  `available_at=09:29` 约束（竞价历史 unknown，缺失按契约规则显式处理）。

## 5. 判定与触发

- 与 v1.3 设计 §5 相同：A 级 ≥ 1 → 起草 v1.5 特征重构（新证据特征转评分或过滤）；
  A 级 = 0 → 回策略前提审查（首板打板前提不成立，讨论终止/换赛道）。
- 本版不调参、不因结果回写候选；`corr_amount_yi` 类登记证据不据此改执行层。

## 6. 输出资产与验收

- 新契约 + 复用 v1.3 计算模块（`feature_diagnosis.py` 只读引用，不修改）+ 只读
  构建器 + 独立验收器 + 离线测试 + 全量回归；输入 pool_survey SHA-256 冻结绑定。
- 全区间 dry-run 与独立验收（3 文件逐行哈希、IC/分档/窗口复算、audit 勾稽、
  数据库写入 0）；证据文档对比 v1.3 vs v1.4 的 24 特征等级迁移。

## 7. 边界

- 不写数据库、不接入 `run_daily.py`；输入只读消费 v1.4 walk-forward 报告冻结件；
- 诊断结论只决定是否起草 v1.5，不直接冻结真实资金配置。
