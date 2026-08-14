# 题材联合交互诊断 v1（H1–H4 前置）设计草案

> 状态：设计草案（随实现冻结）
> 上级契约：`docs/STRATEGY_ROADMAP.md` §3/§7（M4 前置、O1 路径）、
> `docs/BOARD_LADDER_V2_DESIGN.md` §theme_joint（H1–H4 假设登记）、
> `docs/BOARD_LADDER_V2_EVIDENCE.md`（v2 候选层证据，2026-08-12）、
> `docs/FEATURE_DIAGNOSIS_V1_4_DESIGN.md`（判定规则口径来源，2026-08-11）。
> 本层只读、不写生产库、不接入 `run_daily.py`；纯离线，沙箱内可复现。

## 1. 定位与动机

- v1.4 特征诊断（2026-08-11）在 24 个首板链特征上 A 级 = 0；v2 候选层
  （2026-08-12）把前提扩展到 ≤4 板连板梯队并登记了 4 个题材联合假设
  （H1 龙头 / H2 扩散 / H3 梯队 / H4 高度差），但**只登记未诊断**。
- 路线图 M4（2026-08-14 评审版）：H1–H4 题材联合交互诊断前置，用诊断结果
  决定 v2 walk-forward（M5）的排序假设与层优先级；O1 空 → 按 §7 判据评估
  终止方向（转龙虎榜/资金流 O3），不再开 v3 扩池。
- 本层回答两个问题：
  1. H1–H4 及其底层数值特征（`u_concept_count`/`max_u_member_count`/
     `max_u_market_share`）在各自层的母样本上是否具备预登记方向的可预测性；
  2. H1（龙头）基线上叠加 H2/H3/H4 是否进一步拉开收益（交互）。

## 2. 输入资产（冻结绑定）

| 输入 | 目录 | 文件 | SHA-256 |
|---|---|---|---|
| v2 候选层 | `reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038/` | `candidates.csv.gz` | `7d1ab30920af6f086463897d59a2d4b30ec341c24d9a7c8596e090cb2f915797` |
| v1.4 报告母样本 | `reports/walk_forward_v1_4_report_20250116_20260728_d8aac16fa23f_20260812_092947/` | `pool_survey.csv.gz` | `c3d470ce098206764c0c6e44ca7f98f5e246dde18480989f6f397d6dab35d1a9` |

- 冻结绑定同时校验输入 manifest SHA-256（v2 `430742fc...5279`、v1.4 `3eb579d2...d56e`）
  与输入报告提交（v2 `99cc8b8612...`、v1.4 `d8aac16fa2...`），三者一致才放行。
- 两个输入均已是独立验收通过的冻结件；本层只读消费，不修改。

## 3. 母样本与收益口径（分层）

| 层 | 母样本 | 收益口径 | 已知截断 |
|---|---|---|---|
| L1 首板 | v1.4 pool_survey 中 `excluded=False` 且 `mother_net_return` 非空的行（n≈3,678），按 `(trade_date, ts_code)` 左联 v2 L1 题材字段；无 v2 匹配的行题材字段为缺失（n≈520，14%） | `mother_net_return`：D+1 open → D+2 close，扣 20bp（与 v1.4 诊断同源口径） | 与 v1.4 诊断完全可比 |
| L2 二板 | v2 candidates `layer=L2` 且 `excluded=False`，`d1_gap_pct`/`d1_pct_chg` 均非空（n≈535） | `d1_auction_net_return`：D+1 竞价买入 → D+1 收盘，`(1+d1_pct_chg/100)/(1+d1_gap_pct/100)−1−0.002` | 无 D+2 收盘（冻结 CSV 不含），单日探索性口径 |
| L3 连板 | v2 candidates `layer=L3` 且 `excluded=False`，同上（n≈174） | 同上 | 样本小（<200 行），只描述不判门禁 |

- L2/L3 收益为**未复权口径**（冻结 CSV 无复权因子）、单日 horizon，仅作探索性
  诊断并在报告标注；`d1_gap_pct≥9.5` 的一字/秒板开盘行以 `d1_limit_open_proxy`
  标记（不入过滤，审计计数报告），若信号仅来自不可成交行在 O2 单独处理。
- 母样本均为全部合格候选（mother 口径），不按 top2 截断，避免选择偏差；
  `is_top2` 列随样本输出供后续 O2 参考，不参与本层判定。

## 4. H1–H4 预登记假设（先于数据，事后不挑）

| 假设 | 特征 | 类型 | 条件（True=处理组） |
|---|---|---|---|
| H1 龙头 | `theme_leader` | bool | v2 口径：候选属于当日 `u_market_share` 最高题材且 `concept_u_rank=1` |
| H2 扩散 | `theme_diffusion_ge3` | bool | `max_u_member_count ≥ 3` |
| H3 梯队 | `max_is_top3_u_member` | bool | 候选为其题材内 top3 U 成员 |
| H4 高度差 | `height_gap` | numeric（规则二值化） | `0 ≤ height_gap ≤ 2`（不追过高空间） |

- 特征级诊断对 `height_gap` 用**原始数值**（三分位单调性），假设级检验对 H4 用
  登记的**二值规则**；两者均预登记，分别报告。
- 底层数值特征 `u_concept_count`/`max_u_member_count`/`max_u_market_share` 标记
  `role=secondary`，与主特征同口径出 A/B 等级但**不进 12 检验、不进 M4 门禁**。

## 5. 判定规则（复用 v1.3/v1.4 口径，不调参）

- 窗口：W=60 / H=20 / min_window_n=30；分档：bool 二档 / 数值 tercile
  / min_n_per_bucket=10；IC：Spearman 主 / Pearson 辅 / z≈IC×√(n−3) / min_n=3。
- 特征等级（每层 × 每特征）：A = |z|≥2 且同号窗≥60% 且有效窗≥10 且分档方向
  一致 且缺失<50%；B = z 过且（同号窗达标 或 分档方向一致）；其余 none。
- 假设检验（12 检验 = 4 假设 × 3 层，全部预登记）：处理组 vs 对照组均值差
  （Welch t、双侧 p）、二元 IC（0/1 秩相关）+ z、缺失档单独计数不入差分；
  12 个原始 p 做 Benjamini-Hochberg FDR（q=0.10），raw p 与 q 同表输出。
- **敏感性（预登记）**：同一 12 检验在 `v2_raw` 口径下复算（题材字段按 v2 候选
  CSV 原值，无题材数据行 bool 为 False——v2 构建器 `astype(bool)` 的产物；仅 v2
  无匹配行缺失）。理由：M5 walk-forward 实际读取 v2 候选 CSV 原值，若信号只在
  显式缺失分档下成立、在 raw 口径下消失，则操作上不可升排序。敏感性不做 FDR。
- 交互检验（探索性，不参与门禁、不做 FDR）：每层 H1=True/False 基线上叠加
  H2/H3/H4，比较 base∧Hk vs base∧¬Hk 的均值差与 t/p。
- **M4 门禁（预登记，两级）**：
  - `gate_positive_signal`（主口径）：等级=A 且 `ic_sign_consistent_with_hypothesis`
    且假设检验 raw p<0.05 且 diff 符号一致；
  - `robust_positive_signal`（升排序判据）= gate 且**敏感性同时成立**
    （敏感性 p<0.05 且方向一致）；仅 gate 无 robust → 记入 M5 次级对照线；
    全部无 robust → 按路线图 §7 O1 判据处理（不提前宣判、不立即终止）。

## 6. 输出资产与验收

- 输出 6 文件（均带 `row_hash`，业务键唯一，gzip CSV）：
  `sample.csv.gz`（分层母样本）、`feature_diagnosis.csv.gz`（层×特征 A/B 等级）、
  `feature_buckets.csv.gz`（层×特征×分档）、`window_ic.csv.gz`（层×特征×窗口）、
  `hypothesis_tests.csv.gz`（24 行 = 主口径 12 检验 + FDR q + v2_raw 敏感性 12 行，
  业务键 `(layer, hypothesis, semantics)`）、`interactions.csv.gz`（探索交互）。
- 新契约 `schemas/theme_joint_diagnosis_v1.json` + 计算模块
  `scripts/theme_joint_diagnosis.py` + 只读构建器
  `scripts/build_theme_joint_diagnosis_dry_run.py` + 独立验收器
  `scripts/verify_theme_joint_diagnosis_dry_run.py` + 离线测试
  `tests/test_theme_joint_diagnosis_dry_run.py`。
- 全区间 dry-run 与独立验收：6 文件逐行哈希、IC/分档/窗口/假设检验/交互全部
  独立复算、audit/manifest/输入冻结件勾稽、数据库写入 0。

## 7. 边界

- 不写数据库、不接入 `run_daily.py`；工作树不干净拒绝运行（冻结纪律）；
- 结论只决定 M5 walk-forward 的假设优先级与 O2/O3 走向，不直接冻结真实资金配置；
- L2/L3 收益为单日未复权探索口径，任何信号都需 M5 前向模拟复核后才可讨论配置。
