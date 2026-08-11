# 小本金主板首板打板评分模型 v1.1 设计（特征集版本）

> 状态：设计已拍板（2026-08-11，V1.1-D6–D8 按草案建议全部 A），工具实现中/待 dry-run。
> 上级契约：`docs/YOUZHI_FIRST_BOARD_RESEARCH_PROTOCOL.md`、
> `docs/FIRST_BOARD_SCORING_V1_DESIGN.md`（v1 冻结件）、
> `docs/WALK_FORWARD_V1_EVIDENCE.md`（v1.1 触发证据与 V1.1-D1–D5）。
> 前置数据能力版本已完成：D6 竞价 `available_at` 生产回填（2026-08-11，run_id
> `fa3d940e…`，2,908,410 行翻转为 `documented`/`09:29:00+08`）→ 竞价研究层 pre_open
> 重跑与独立验收（提交 `0711cb4`，manifest SHA-256 `8c47f8b5...f1920c4`）。
> 本文是 v1.1 特征集版本设计；只读、不写生产库、不接入 `run_daily.py`，v1 冻结件
> 原样保留可回滚。

## 1. 版本定位与变更维度（§10.3 单变量纪律）

- 变更维度：**特征集**。具体为两项：
  1. 激活竞价分（V1.1-D1 数据能力解锁后的消费）：新增第 5 分项 `score_auction`，
     基于 D+1 9:25 集合竞价（`stk_auction_research_v1` pre_open 产物）；
  2. 概念缺失惩罚（V1.1-D2 已拍板）：概念类特征缺失时施加总分惩罚，替代 v1 的
     “缺失即 0 分、与正常低分不可区分”。
- 不动的维度：候选池既有硬条件、止损/熔断/截断参数、市场范围、权重结构原则
  （保持等权，见 §4 的机械重排说明）。不调参：v1.1 断点在冻结时一次拍板写入清单，
  任何后续调整必须是新版本。
- 排除项：市场状态过滤（V1.1-D3 暂缓）、双槽轮换执行参数（V1.1-D4 只读复核，
  与本版本并行出结论）、旧口径锚点复算（保持 track A/B 双轨不混算）。

## 2. 触发依据（§10.2(5) 特征审查）

- v1 walk-forward 门禁预判 g1–g3 未过、评分区分度近零且方向翻转（total_score
  corr −0.0160、高分档 mean −0.70% 劣于低分档 +0.10%）；主题/市场分滚动窗口
  13/16 与 13/16 为负——特征集审查触发成立（详见 `WALK_FORWARD_V1_EVIDENCE.md` §3）。
- 竞价诊断（D6 前仅登记，§3.8）：`d1_gap_pct` corr −0.0154，低 gap 三档
  mean +0.76% vs 高 gap −0.23%——方向与“高开越强越好”直觉相反；`d1_auction_amount`
  corr −0.0102。v1.1 竞价分设计原则据此定为“**过滤极端高开 + 弱单调强度**”，
  不采用越高越好直觉。
- 概念缺失 26.1%（全池 19,619）/ 15.2%（合格 6,139）→ V1.1-D2 缺失惩罚，保留
  84.8% 非空样本信息。

## 3. 决策时点语义（D+1 盘前 9:25–9:29）

- 候选池在 **D 收盘后**定义（与 v1 完全一致的硬条件），叠加 V1.1-D6 高开硬过滤在
  **D+1 盘前 9:25** 竞价可观测后生效（`d1_gap_pct ≥ 8%` 排除）；其余硬条件仍只依赖
  D 及以前数据。
- D+1 9:25 集合竞价结果（`available_at=09:29:00+08`，PIT 安全）可得后，追加竞价分并
  重排/截断 → **实际选股时点 = D+1 盘前（9:29）**；买入 = D+1 9:30 连续竞价，回测
  从 9:30 开始模拟成交（沿用父协议/回补设计 §7：不得宣称以同一次 9:25 集合竞价价格
  成交）。
- 竞价研究层输入切换：`reports/stk_auction_research_dry_run_20250116_20260806_
  0711cb4530b7_20260811_115551`（`decision_time_scope=pre_open`、
  `eligible_pre_open=true`、`pit_safe_historical_claim=true`）。
- v1.1 契约 `decision_time_policy`：`historical_default="pre_open"`、
  `eligible_pre_open=true`、`eligible_intraday=false`、
  `auction_weight=0.2`、`auction_scope="pre_open"`。

## 4. 评分骨架 v1.1

```text
total = 0.20·事件 + 0.20·题材 + 0.20·资金 + 0.20·市场 + 0.20·竞价
        − concept_missing_penalty · I(概念缺失)
```

- 权重：v1 为四分项等权 0.25（`auction_weight=0`）；v1.1 激活第 5 分项后按“等权”
  原则机械重排为 5×0.20。这是特征集激活的必然结果，非样本调参；版本 diff 与原因
  写入清单。
- `min_total_score=0.5`、`max_candidates_per_day=2`、分项 0–1、缺失显式标记——
  均与 v1 一致。

### 4.1 竞价分（新，D+1 盘前）

`score_auction = mean(高开分, 竞价强度分, 竞价环境分)`，三个子分各 0–1，任一缺失按
v1 规则记 0 并写 `missing_reason`。

- **高开分**（`d1_gap_pct`）：按 §2 证据，极端高开是追高风险而非强度。断点草案：
  `[0%, 5%) → 1.0`（温和高开）、`[5%, 8%) → 0.5`、`≥8% → 0.0`、`<0% → 0.5`（低开
  弱信号中性偏弱）。待拍板 V1.1-D6（含是否升级为候选池硬条件）。
- **竞价强度分**：`d1_amount_rank`（全市场竞价成交额排名，越小越强）为主，
  `d1_volume_ratio` 为辅。断点草案：`rank ≤ 1000 → 1.0`、`1000 < rank ≤ 3000 → 0.5`、
  `> 3000 → 0.0`；`vol_ratio ≥ 2 → 1.0`、`[1.2, 2) → 0.5`、`< 1.2 → 0.0`。待拍板。
- **竞价环境分**：`d1_gap_positive_ratio`（全市场高开广度）与 `d1_market_amount_total`
  （竞价总量）二选一或都纳入，草案建议纳入 `d1_gap_positive_ratio`（断点
  `≥0.5 → 1.0`、`[0.3, 0.5) → 0.5`、`<0.3 → 0.0`）。待拍板 V1.1-D7。

### 4.2 概念缺失惩罚（V1.1-D2）

- 定义：`concept_missing = 概念归属四项（max_u_market_share / max_hot_num /
  broad_u_concept_count / max_is_top3_u_member）全部缺失`（对应
  `stock_concept_day` 无该股当日行或字段为空）。
- 规则：`score_theme` 记 0 且 `missing_reason` 含 `concept_missing`（与 v1 一致），
  同时在 `total_score` 上减去冻结惩罚常量 `concept_missing_penalty`（草案
  **0.10**，待拍板 V1.1-D8）。惩罚只针对“无题材归属数据”，有数据但弱不惩罚；
  84.8% 非空样本不受影响。
- 落盘：新增 `concept_missing_penalty_applied`（true/false）列，惩罚值与总分公式
  可逐行复算。

## 5. 候选池与硬条件

- 与 v1 完全一致：U 首板、`research_eligible_post_close`、事件冲突/源缺口排除、
  主板、排除 ST、上市 ≥60 日、成交额 >5 亿、非一字板（`ll_first_time` 口径）。
- **V1.1-D6 已拍板（硬条件）**：`d1_gap_pct ≥ 8%`（`max_d1_gap_pct=8.0`）且可观测
  时排除，exclude reason `one_word_open_gap_risk`；竞价数据缺失（D+1 无竞价行）
  不排除，按缺失记 0 分，防止误杀无竞价数据证券。
- 竞价强度与竞价环境以软分项表达（见 §4.1），不改变候选池其余维度。

## 6. 工具与落盘（按 §10.4 全套冻结件）

- 新契约 `schemas/first_board_scoring_v1_1.json`（schema_version=1；v1 契约
  `schemas/first_board_scoring_v1.json` 原样保留）；
- 新计算模块 `scripts/first_board_scoring_v1_1.py`（并行实现，不修改 v1 模块；
  共享 v1 的候选池/断点评分/哈希工具函数以参数化复用或复制冻结）；
- 新构建器 `scripts/build_first_board_scoring_v1_1_dry_run.py`：输入事件层
  （`1c582f6`）+ 概念层（`cd2c8dc`）+ 竞价层（`0711cb4` pre_open）冻结 CSV +
  只读 SQL；输出 `candidates.csv.gz`（含竞价分/惩罚列）+
  `market_summary.csv.gz` + audit/manifest；无 `--apply`、只读事务、绑定干净提交；
- 新独立验收器 `scripts/verify_first_board_scoring_v1_1_dry_run.py`（先例：
  v1 验收器）；
- walk-forward：复用 `scripts/run_walk_forward_dry_run.py --candidates-dir <v1.1 产物>`
  与 `schemas/walk_forward_v1.json`（若契约字段含竞价分/惩罚需按版本登记，冻结前确认）。

## 7. 待拍板决策点（V1.1 特征集版本）

| 编号 | 决策点 | 草案建议 | 影响 |
|---|---|---|---|
| V1.1-D6 | 高开过滤形态：软分项 vs 候选池硬条件（`d1_gap_pct ≥ 8%` 排除） | **已拍板（A，硬条件）**：`non_one_word_open_gap=true`、`max_d1_gap_pct=8.0` | 合格池规模变化在 dry-run 审计中报告（`one_word_open_gap_risk` 计数） |
| V1.1-D7 | 竞价分子分组成与断点（高开/强度/环境） | **已拍板（A，按 §4.1 草案）**：`auction_gap_pct`/`auction_amount_rank`/`auction_volume_ratio`/`auction_gap_positive_ratio` 四子分 | 断点写入 `first_board_scoring_v1_1.json`，禁止样本内调优 |
| V1.1-D8 | 概念缺失惩罚常量 | **已拍板（A，`0.10`）**：`scoring.concept_missing_penalty=0.10` | 影响缺失样本排序；dry-run 审计报告 `concept_missing_penalized` 计数 |

## 8. 验收与对比

1. 全套冻结件（本文 + `first_board_scoring_v1_1.json` + 计算模块/构建器/测试）干净
   提交 + SHA-256；
2. 交集窗口 dry-run（20250116–20260728）→ 独立验收通过（逐行哈希、决策时点
   `pre_open`、竞价分/惩罚复算、audit 勾稽、数据库写入 0）；
3. walk-forward v1.1 对比报告：**vs v1（同一 harness、同一门禁）+ vs 首板母样本
   锚 −9.593%（双轨）**；对比维度：门禁 g1–g3、区分度（corr/分位）、熔断跳过率、
   双槽对称性；
4. 任一失败按 §10.4 回滚 v1 参数，禁止回写旧候选与模拟成交；对比报告通过后才
   冻结前向模拟配置（V1.1-D5 前提）；
5. 本版本不输出“可直接实盘”结论；真实资金前向模拟仍待门禁与人工 9:25 竞价记录。

## 9. 边界

- 不修改 `get_strategy_picks()`/`export_report.py`/`run_daily.py`；不写数据库；
- 不覆盖 v1 候选与 walk-forward 产物（保留 `449f626`/`887ed03` 基线）；
- 竞价成交模拟纪律不变：回测从 9:30 连续竞价开始，禁止用 9:25 集合竞价价成交；
- 概念研究层（`post_close_only`）与 v1 一致，本版本不改变其口径。
