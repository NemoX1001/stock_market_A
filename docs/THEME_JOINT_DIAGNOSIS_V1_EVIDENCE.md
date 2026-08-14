# theme_joint_diagnosis v1（H1–H4 题材联合诊断）dry-run 与独立验收（2026-08-14）

> 上级契约：`docs/STRATEGY_ROADMAP.md`（M4 前置、B2-D8/B2-D9、O1 路径）、
> `docs/THEME_JOINT_DIAGNOSIS_V1_DESIGN.md`（本层设计）、`docs/BOARD_LADDER_V2_DESIGN.md`
> §theme_joint（H1–H4 假设登记）。
> 全区间报告：`reports/theme_joint_diagnosis_v1_20250116_20260728_f8a76409d328_20260814_104413`
> manifest SHA-256：`1721e5ac114b62e43417645137105099e469b22ec9aa60a3c962d75dfe91fb89`
> 冻结提交：`99cc8b86122609149fbb7a96feb742f1094bb160`（v2 输入契约）/
> 报告提交 `f8a76409` / 验收提交 `fddffc0`。
> 本文结论：**无 robust A 级正信号**。L1 H3（`max_is_top3_u_member` 同题材梯队地位）
> 仅在主口径（无题材数据行置缺失）下 A 级（z=2.873、p=0.0035、q=0.0035、同号窗
> 91.7%），v2_raw 敏感性 p=0.0996 不显著 → gate=True / robust=False / conflict=True；
> L2 H4（`height_gap`）主口径方向正但 p=0.121 弱证据；其余 20 行诊断全部 none。
> 按路线图 M4 判据 → **不触发 B2-D9 升排序**，v2 walk-forward（M5）以中性基线为主，
> 进入路线图 §7.3 判定链。

## 1. 输入与口径

- 输入：v2 候选 `candidates.csv.gz`（board_ladder_v2 全区间，冻结 `99cc8b8`）+
  v1.4 `pool_survey.csv.gz`（冻结 `d8aac16`）；两目录六文件 SHA-256 由契约
  `frozen_binding` 绑定并逐项校验。
- 母样本：L1 = v1.4 母样本（`excluded=False` 且 `mother_net_return` 非空）左联 v2 L1
  题材字段；L2/L3 = v2 合格行（`excluded=False` 且 D+1 `d1_gap_pct`/`d1_pct_chg`
  齐全），ret = D+1 竞价买入→收盘净收益（扣 20bp）。
- 主口径 `theme_missing_split`：无题材数据行（`max_u_member_count` 为空）题材字段
  显式置缺失；敏感性 `v2_raw`：保留 v2 候选 CSV 原值（无题材数据行 bool 为 False，
  v2 构建器 `astype(bool)` 的产物）。
- 假设方向：H1 `theme_leader`（龙头）、H2 `theme_diffusion_ge3`（扩散）、
  H3 `max_is_top3_u_member`（梯队）登记正向；H4 `height_gap`（高度差）登记负向。
- 检验：Welch t（treated vs untreated 净收益差）、BH-FDR（仅主口径 12 行）、
  A/B/none 等级门禁（z / 同号窗 / 单调一致 / 缺失率按契约 `decision_rules`）；
  输出 24 行（主 12 + 敏感性 12），18 行 H1×H2/H3/H4 交互为探索性描述、不判门禁。

## 2. 验收结果

| 指标 | 值 |
|---|---|
| 母样本 sample | 4,387（L1=3,678 L2=535 L3=174） |
| 特征诊断 diagnosis | 21（level_a=1、level_b=0、none=20） |
| 假设检验 | 24（主 12 + 敏感性 12） |
| 门禁 / robust / conflict | gate=['L1:H3'] / robust=[] / conflict=['L1:H3'] |
| 交互行 | 18 |
| 交易日 | 352 |
| 数据库写入 | 0（纯离线） |

- 独立验收逐项复算：6 文件逐行哈希、样本业务键与逐值、诊断（IC/方向/分档/窗口/
  A/B 等级）、24 行假设检验（含 FDR 与 gate/robust/conflict 判定）、18 行交互、
  audit/manifest 勾稽全部通过；冻结输入哈希与契约 `frozen_binding` 一致。

## 3. 关键结果

### 3.1 主口径假设检验（12 行，含 FDR）

| 层 | 假设 | treated n | untreated n | treated 均值 | untreated 均值 | diff | p | fdr_q | 判定 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| L1 | H1 | 120 | 2,463 | +0.8200% | +0.8395% | −0.02pp | 0.983 | 1.0 | none |
| L1 | H2 | 1,817 | 766 | +1.0194% | +0.4096% | +0.61pp | 0.533 | 0.977 | none |
| L1 | H3 | 2,521 | 62 | +0.9162% | −2.3165% | **+3.23pp** | **0.0035** | **0.0035** | **A（gate）** |
| L1 | H4 | 485 | 2,673 | +0.1645% | +0.7631% | −0.60pp | 0.406 | 0.558 | none |
| L2 | H1 | 40 | 410 | −0.4221% | −0.3915% | −0.03pp | 0.971 | 1.0 | none |
| L2 | H2 | 316 | 134 | −0.4819% | −0.1875% | −0.29pp | 0.604 | 1.0 | none |
| L2 | H3 | 445 | 5 | −0.3790% | −1.7436% | +1.36pp | 0.504 | 0.792 | none |
| L2 | H4 | 229 | 306 | −0.1265% | −0.8374% | +0.71pp | 0.121 | 0.133 | none（弱方向） |
| L3 | H1 | 22 | 128 | −0.1838% | +0.3304% | −0.51pp | 0.710 | 1.0 | none |
| L3 | H2 | 114 | 36 | +0.2476% | +0.2786% | −0.03pp | 0.978 | 1.0 | none |
| L3 | H3 | 149 | 1 | +0.2751% | −2.7362% | +3.01pp | n/a | n/a | none（样本不足） |
| L3 | H4 | 109 | 65 | −0.2117% | +0.8068% | −1.02pp | 0.277 | 0.339 | none |

### 3.2 敏感性（v2_raw）对比——唯一候选 A 级被证伪

| 层 | 假设 | 主口径 p | v2_raw p | 结论 |
|---|---|---:|---:|---|
| L1 | H3 | 0.0035 | **0.0996** | 显著性依赖缺失分档；v2_raw 下不显著 → robust=False、conflict=True |
| L2 | H4 | 0.121 | 0.121 | 主/敏感性一致（L2 `height_gap` 无题材缺失行）→ 弱方向但未达门禁 |
| 其余 10 行 | — | ≥0.28 | ≥0.14 | 主/敏感性均无信号 |

- L1 H3 主口径 z=2.873、同号窗 12 个有效窗口中 11 正（91.7%）、单调 binary 一致、
  缺失率 29.8% 未超上限 → 满足 A 级；但 v2_raw（无题材数据行视为 False）下
  treated 2,521 / untreated 637、p=0.0996 → 0.05 不显著。
- 说明：v2 构建器对无题材数据行（`max_u_member_count=""`）用 `astype(bool)` 产出
  False，因此 v2_raw 把 1,095 行「无题材」并入 untreated，稀释了信号；两种分档
  语义下信号不稳健，按契约不判定为 robust A 级。

### 3.3 交互（探索性，不判门禁）

- 唯一显著交互：L1 `H1=false × H3`（n_base=2,463，加 H3 后 +0.9210% vs 未加
  −2.3165%，diff +3.24pp、t=2.911、p=0.0041）——与 H3 主口径同源，仍依赖缺失
  分档；其余 17 行 p ≥ 0.065，无结构信号。
- 结论：H1–H4 联合/交互维度未提供超越单假设的可复用信号。

## 4. 结论与路线图落点

- **M4（B2-D8）已执行**：H1–H4 题材联合诊断前置完成，结论无 robust A 级正信号。
- **B2-D9 未触发**：唯一 A 级（L1 H3）在敏感性下不稳健，不升为该层排序信号；
  v2 题材联合维度维持「仅诊断」。
- **进入 M5**：v2 分层 walk-forward 以中性基线为主（预登记对照线），L2 H4 弱方向
  仅作描述性对照；三层全不过 → 回前提审查。
- **O1 判据**：诊断空 → 按路线图 §7.3 进入 O2（v2 walk-forward 带对照线）；
  若 M5 成交层仍负，按 O4/S-D2 终止「涨停竞价追涨」方向，转 O3（龙虎榜/资金流）
  或换赛道；不再开 v3 扩池。

## 5. 实现期修复记录（冻结前）

- 构建器：收尾打印误用 `counts['window']`（window 是 audit 顶层键）；manifest 遗漏
  共享诊断模块 `feature_diagnosis.py` 哈希键（验收 `verify_environment` 拒绝）；
  manifest 哈希在临时目录 rename 后路径失效。
- 验收器：样本键列改经 index 比较（set_index 后按列取键 KeyError）；`to_float` 把
  NaN 归一为 None（缺失 vs 缺失误判）；题材缺失置空列与模块对齐（`height_gap`
  保留 v2 原值，不随缺失置空）；`ic_sign_consistent_with_hypothesis` 与模块
  `ic_sign_consistent` 对齐（bool 需 `binary`、非 bool 正期望需 `asc 且 ic>0`）；
  bool 分档统计 `round(float(...), 6)` 与共享 `feature_diagnosis.py` 对齐
  （`round(np.float64, 6)` 与 `round(float, 6)` 二进制舍入差异）；收尾打印
  `audit['window']`。
- 单元测试 10 项全绿；dry-run 与验收均在干净工作树下完成，数据库写入 0。
