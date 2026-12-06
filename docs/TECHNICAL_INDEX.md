# 技术资产索引

## Codex CLI 接手入口（2026-12-05）

| 资产 | 用途 |
|---|---|
| `AGENTS.md` | 仓库级代理规则：安全边界、测试、文档同步与 Git 纪律 |
| `TASKS.md` | 当前任务、阻断与待决策台账；优先于历史文档中的旧“下一步” |
| `docs/PROJECT_MAP.md` | 全项目资料分类地图与状态判读规则 |
| `docs/CODEX_CLI_HANDOFF.md` | 分支、HEAD、脏工作树和接手建议快照 |

以下原索引保留为逐资产历史说明；新增或改变正式入口时同时维护本文件与
`docs/PROJECT_MAP.md`。

本页是项目继承入口。先看状态，再按任务进入对应文档；不要仅凭脚本文件名猜测生产边界。

## 项目入口

| 资产 | 用途 |
|---|---|
| `README.md` | 项目定位、快速开始和文档导航 |
| `PROJECT_STATUS.md` | 当前生产基线、已完成能力、限制和下一步 |
| `CHANGELOG.md` | 架构、口径、迁移和验收的时间线 |
| `run_daily.py` | 当前每日正式入口（2026-08-17 起一键闭环：四源发布链
  → 数据入库 + 复盘 Excel → 三线策略 → A线/M6/BC1 trades 回填 →
  `regime_forward_tracker.py` 前向 regime 分桶观察；`--skip-four-sources`
  / `--database` 可选；四源逻辑在 `scripts/daily_four_sources.py`） |
| `run_backfill.py` | 当前日频历史回溯入口 |

## 核心文档

| 文档 | 何时查阅 |
|---|---|
| `docs/ARCHITECTURE.md` | 理解组件、数据分层和依赖方向 |
| `docs/PIPELINE.md` | 调整运行顺序、核心/可选任务和失败策略 |
| `docs/DATA_DICTIONARY.md` | 编写 SQL、换算单位或增加字段之前 |
| `docs/OPERATIONS.md` | 手动运行、回溯、备份、迁移和恢复 |
| `docs/RELIABILITY.md` | 修改事务、幂等、数据质量或授权门禁时 |
| `docs/DEVELOPMENT_STANDARD.md` | 开发规范：状态记录、变更门禁、数据契约与模型替换基础 |
| `docs/DATABASE_AUDIT_20260728.md` | 查询初始生产库问题及既有迁移执行证据 |

## 涨停事件与小资金研究

| 资产 | 状态与用途 |
|---|---|
| `docs/YOUZHI_FIRST_BOARD_RESEARCH_PROTOCOL.md` | 已冻结的逆势首板研究与前向模拟契约 |
| `docs/FIRST_BOARD_SCORING_V1_DESIGN.md` | 小本金主板首板打板评分模型 v1 设计草案：候选池、特征-决策时点矩阵、评分骨架、交易纪律（竞价价锚止损/熔断/三层基准）、D6–D12 决策点、§10 版本迭代与反馈通道（工具待实现） |
| `docs/FIRST_BOARD_DECISION_CHECKLIST.md` | D6–D12 逐项拍板清单：选项、v1 推荐、影响与状态留白（D11/D12 已拍板，D6–D10 待拍板） |
| `docs/FIRST_BOARD_LEGACY_REVIEW.md` | 旧策略与旧 AI Prompt 定向核对（2026-08-09）：逆势首板母集口径对照、prompt 硬规则决策时点归类、-9.593% 基准复现路径；并入 T4 冻结件 |
| `schemas/first_board_scoring_v1.json` | 首板评分 v1 契约：候选池硬条件、固定断点评分（权重 0.25×4、min_score 0.5、每日 ≤2 只）、输出列与决策时点策略 |
| `scripts/first_board_scoring.py` | 首板评分 v1 离线可测计算模块：候选池判定、市场情绪、分项评分、排名截断、行哈希 |
| `scripts/build_first_board_scoring_dry_run.py` | 首板评分 v1 只读 dry-run 构建器：三个研究层冻结 CSV + 五表只读 SQL，按日流式输出候选/市场摘要/审计/清单（“非一字板”用事件层 `ll_first_time`；15 项测试通过；2026-08-09 提交 `449f626` 全区间完成：19,619 事件 / 6,139 合格 / 614 top2 / 369 交易日，数据库写入 0） |
| `tests/test_first_board_scoring_dry_run.py` | 已通过；15 项离线测试（契约、候选池、市场情绪、评分断点、排名截断、哈希） |
| `scripts/verify_first_board_scoring_dry_run.py` | 只读独立验收；逐行复算行哈希（复刻 `hash_series` 内存格式化：`%.10g`/bool→`1/0`/`max_is_top3_u_member` 原文/排除行 `rank_in_day`→`<NA>`）、业务键唯一、排除原因一致性、评分分量/总分重算、missing↔空特征映射、单日 top2≤2、决策时点、audit/manifest/输入三 manifest 哈希勾稽、数据库写入 0（8 项测试通过） |
| `tests/test_verify_first_board_scoring_dry_run.py` | 已通过；8 项验收器离线测试（合法通过 + 7 类篡改/违规拒绝） |
| `schemas/first_board_scoring_v1_1.json` | 首板评分 v1.1 冻结契约：等权 5×0.20、`auction_scope=pre_open`、候选池高开硬过滤（`max_d1_gap_pct=8.0`）、竞价四子分断点、`concept_missing_penalty=0.10`；输出新增 `concept_missing_penalty_applied` |
| `scripts/first_board_scoring_v1_1.py` | 首板评分 v1.1 离线可测计算模块：复用 v1 共享函数，新增竞价分/概念缺失惩罚/高开硬过滤（v1 模块未修改） |
| `scripts/build_first_board_scoring_v1_1_dry_run.py` | 首板评分 v1.1 只读 dry-run 构建器：竞价层输入为 pre_open 产物（提交 `0711cb4`），audit 新增 `concept_missing_penalized`；2026-08-11 提交 `1be47a1` 全区间 dry-run 完成（19,619 事件 / eligible 5,970 / top2 676 / 惩罚 5,122 / 369 交易日，数据库写入 0） |
| `scripts/verify_first_board_scoring_v1_1_dry_run.py` | 首板评分 v1.1 独立只读验收：决策时点 `pre_open`、竞价分 0–1 与惩罚逐行复算、`one_word_open_gap_risk` 计数、audit 惩罚计数勾稽（8 项测试通过） |
| `tests/test_first_board_scoring_v1_1_dry_run.py` | 已通过；18 项离线测试（契约、高开过滤、竞价分断点、概念缺失惩罚、排名、哈希） |
| `tests/test_verify_first_board_scoring_v1_1_dry_run.py` | 已通过；8 项验收器离线测试（合法通过 + 篡改/违规拒绝） |
| `docs/WALK_FORWARD_V1_REPORT_DESIGN.md` | 首板评分 v1 walk-forward 报告设计草案（2026-08-09）：母样本/候选漏斗走查、时间顺序滚动窗口（W=60/H=20、权重冻结仅报告）、D+1 回放契约（买入近似/止损/熔断/空仓/一字板）、三层基准、输出清单与独立验收约定；WF1–WF5 按 v1 建议值执行 |
| `schemas/walk_forward_v1.json` | walk-forward v1 冻结参数契约：滚动窗口、执行参数（双槽/成本 20bp/止损 3%/滑点 0.5%/熔断）、基准与门禁阈值、输出列 |
| `scripts/walk_forward.py` | walk-forward 离线可测计算模块：D+1 回放（止损/熔断/空仓/一字板/双槽权益）、母样本收益、滚动窗口、分组绩效、门禁判定、指数基准与 Calmar |
| `schemas/walk_forward_v1_1.json` | walk-forward v1.1 冻结契约：frozen_binding 指向 v1.1 候选产物（提交 `1be47a1` + manifest `7026ebce...f0`）；pool_survey 新增 `score_auction`/`concept_missing_penalty_applied`，rolling_windows 新增 `mean_score_auction`/`corr_auction`（v1 契约原样保留） |
| `scripts/walk_forward_v1_1.py` | walk-forward v1.1 离线可测计算模块：复用 v1 撮合/熔断/门禁/基准函数，仅重写 `rolling_windows` 为五分量区分度（含竞价分 corr_auction）；v1 模块未修改 |
| `scripts/run_walk_forward_v1_1_dry_run.py` | walk-forward v1.1 只读构建器：候选输入绑定 v1.1 产物（`first_board_scoring_v1_1_dry_run_..._1be47a1adf37_...`），输出 `walk_forward_v1_1_report_<区间>_<提交>_<时间戳>/`；audit/manifest 模式 `walk_forward_v1_1_report`；21 项测试通过；2026-08-11 提交 `0964aac` 全区间 dry-run 完成（eligible 5,970 / top2 676 / 可成交 104 / 母样本 5,868 / 366 交易日，数据库写入 0，manifest SHA-256 `cc793116...9507`） |
| `scripts/verify_walk_forward_v1_1_dry_run.py` | walk-forward v1.1 独立只读验收：pool_survey `total_score` 按 5×0.20 权重 + 概念缺失惩罚逐行复算、滚动窗口 `corr_auction`/`mean_score_auction` 复算、其余撮合/熔断/门禁与 v1 验收器同口径；14 项测试通过 |
| `tests/test_walk_forward_v1_1_dry_run.py` | 已通过；21 项离线测试（契约冻结绑定、竞价分滚动窗口、pool_survey 新列、撮合/熔断/门禁复用） |
| `tests/test_verify_walk_forward_v1_1_dry_run.py` | 已通过；14 项验收器离线测试（含概念缺失惩罚总分一致性正反用例） |
| `reports/walk_forward_v1_1_report_20250116_20260728_0964aac74c4f_20260811_131941/` | walk-forward v1.1 全区间 dry-run 产物；manifest SHA-256 `cc793116...9507`；正式独立验收已于 2026-08-11 提交 `9fd4c8f` 通过；对比结论见 `docs/WALK_FORWARD_V1_1_EVIDENCE.md` |
| `docs/WALK_FORWARD_V1_1_EVIDENCE.md` | walk-forward v1.1 对比报告（2026-08-11）：门禁 g1–g3 未过且相对 v1 微幅变差、区分度仍 ≈ 0（竞价分唯一新正分量但无稳定方向）、高开过滤/概念惩罚归因、熔断 69.5%、市场状态与双槽分组、结论为不采纳 v1.1 特征集并给出下一迭代候选（D3 市场状态过滤 / 双槽机制复核） |
| `docs/FIRST_BOARD_SCORING_V1_2_DESIGN.md` | 首板评分 v1.2 设计草案（2026-08-11）：激活 V1.1-D3 先验登记项——市场状态过滤（执行层空仓纪律，D+1 盘前按 D 收盘口径 SH 20 日累计 ≥2.0% 当日空仓），候选基线 v1 `449f626`、阈值沿用冻结 2.0% 不调参；待拍板 V1.2-D1 过滤形态（A 执行层/B 候选池/C 只做 down）与 V1.2-D2 双槽复核交付 |
| `schemas/walk_forward_v1_2.json` | walk-forward v1.2 冻结契约：`execution.market_state_skip=["up"]`、trades 输出新增 `market_state_skip`；frozen_binding 指向 v1 候选产物（提交 `449f626` + manifest `108c205c...dce1f`），执行/门禁/滚动窗口参数与 v1 一致 |
| `scripts/walk_forward_v1_2.py` | walk-forward v1.2 离线可测计算模块：复用 v1 撮合/熔断/门禁/基准函数，`simulate_main_account` 新增 `sh_cum20` 空仓路径（up 状态日生成 `skipped_reason="market_state_up"` 记录、不撮合、不触发熔断计数），无 cum20 时回退 v1 并补 `market_state_skip=False` |
| `scripts/run_walk_forward_v1_2_dry_run.py` | walk-forward v1.2 只读构建器：候选输入绑定 v1 产物（`first_board_scoring_dry_run_..._449f6263e354_...`），按 D 收盘口径 SH 20 日累计判定市场状态；2026-08-11 提交 `e1e84f7` 全区间 dry-run 完成（eligible 6,139 / top2 614 / 可成交 96 / 熔断跳过 75 / 市场空仓 147 日 / 母样本 5,987 / 366 交易日，数据库写入 0，manifest SHA-256 `6fe56f1d...bc8`） |
| `scripts/verify_walk_forward_v1_2_dry_run.py` | walk-forward v1.2 独立只读验收：与 v1 验收器同口径 + mskip 不变量（空仓行不可成交、无 sleeve、`skipped_reason` 必须 `market_state_up`、与熔断互斥、价格字段全空）；14 项测试通过 |
| `tests/test_walk_forward_v1_2_dry_run.py` | 已通过；28 项离线测试（含 market_state 分类、up 跳过/range/down 撮合、混合日、与熔断互斥、无 cum20 回退 v1） |
| `tests/test_verify_walk_forward_v1_2_dry_run.py` | 已通过；14 项验收器离线测试（合法回退 + market_state_skip 合法运行 + mskip 违规拒绝 + 既有篡改拒绝） |
| `reports/walk_forward_v1_2_report_20250116_20260728_e1e84f7f0f98_20260811_220757/` | walk-forward v1.2 全区间 dry-run 产物；manifest SHA-256 `6fe56f1d...bc8`；正式独立验收已于 2026-08-11 提交 `e1e84f7` 通过；对比结论见 `docs/WALK_FORWARD_V1_2_EVIDENCE.md` |
| `docs/WALK_FORWARD_V1_2_EVIDENCE.md` | walk-forward v1.2 对比报告（2026-08-11）：up 空仓移除 v1 中 70.4% 亏损来源（up 桶 50 笔 sum −1.2443），净值 0.4312→0.5518、最大回撤 −60.68%→−44.82%，g1/g2 明显收敛但 g1–g3 未过、区分度仍 ≈ 0；判定为有效执行层风控证据、不冻结真实资金配置，下一迭代转向信号侧逐特征可预测性实验 |
| `docs/FIRST_BOARD_SCORING_V1_3_DESIGN.md` | 首板评分 v1.3 设计草案（2026-08-11）：信号侧只读诊断——24 特征（19 原始 + 4 分项分 + total_score 基准）的全区间 Spearman IC/z、三分位单调性、滚动窗口（W=60/H=20）同号占比，输入复用 v1.2 已验收 `pool_survey.csv.gz`（5,987 笔）；判定规则预登记 A/B/无证据三级；待拍板 V1.3-D1–D4（输入资产/阈值/分档/竞价特征纳入） |
| `schemas/feature_diagnosis_v1.json` | v1.3 冻结契约：24 特征清单（组/决策时点/is_bool/baseline_only）+ 窗口 W=60/H=20 + 三分位（min_n=10）+ 判定规则（A=z≥2 且同号窗≥60% 且有效窗≥10 且分档方向一致 且缺失<50%）+ 输出列；frozen_binding 绑定 v1.2 报告 `e1e84f7` + manifest `6fe56f1d...bc8` + pool_survey `4831089d...` |
| `scripts/feature_diagnosis.py` | v1.3 离线可测计算模块：全区间 Spearman/Pearson IC、z、三分位分档（bool 特征按 0/1 两档）、滚动窗口同号占比/中位/min/max、A/B/无证据判定、行哈希 |
| `scripts/run_feature_diagnosis_dry_run.py` | v1.3 只读构建器：输入绑定 v1.2 已验收 `pool_survey.csv.gz`，无 `--apply`、无数据库连接；输出 `feature_ic.csv.gz`（24 行）+ `feature_buckets.csv.gz` + `window_ic.csv.gz` + audit/manifest；2026-08-11 提交 `f9358e6` 全区间完成（features 24 / level_a 2 / level_b 6 / 交易日 365，数据库写入 0，manifest SHA-256 `c1c4ad2e...a9dcf`） |
| `scripts/verify_feature_diagnosis_dry_run.py` | v1.3 独立只读验收：从 pool_survey 独立复算 IC/分档/窗口/判定/逐行哈希（bool 列规范化、bool 特征 `0/1`→asc/desc、desc 均值排除 missing 桶、业务键与复算交叉核对），不信任清单声明；8 项测试通过 |
| `tests/test_feature_diagnosis_dry_run.py` | 已通过；15 项离线测试（IC/z/分档单调/窗口稳定性/判定等级/哈希/空样本） |
| `tests/test_verify_feature_diagnosis_dry_run.py` | 已通过；8 项验收器离线测试（合法通过 + 哈希/行哈希/复算/重复业务键/audit 计数/DB 声明/输入池篡改拒绝） |
| `reports/feature_diagnosis_v1_20250116_20260728_f9358e6f3457_20260811_225103/` | v1.3 全区间 dry-run 产物；manifest SHA-256 `c1c4ad2e...a9dcf`；正式独立验收已于 2026-08-11 提交 `f9358e6` 通过；证据见 `docs/FEATURE_DIAGNOSIS_V1_EVIDENCE.md` |
| `docs/FEATURE_DIAGNOSIS_V1_EVIDENCE.md` | v1.3 单特征可预测性诊断证据报告（2026-08-11）：24 特征逐项 IC/分档/窗口/判定；A 级 2 = `max_board_height`（z −3.258、同号窗 0.875、desc）与 `broad_u_concept_count`（z −2.126、同号窗 0.750、desc），方向均负（过热/分散→更差）；B 级 6（含 `total_score` 基准，再次确认无区分度）；下一步按设计 §5 起草 v1.4 特征重构 |
| `docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md` | 首板评分 v1.4 特征重构设计草案（2026-08-11，待拍板 V1.4-D1–D5）：A 级 ≥ 1 触发；草案建议两段式 = A 级负向风险过滤（`max_board_height`/`broad_u_concept_count` 硬过滤）+ 精简评分（无证据 16 特征移出）+ 竞价仅审计；`ll_open_times` 离散分档复核后再议；沿用 g1–g6 同门禁冻结；只动评分维度，候选/执行不动；§2.1 前置复核已完成（p1/p99 截尾 IC 24 特征无一方向翻转，A 级信号非单点极值驱动） |
| `schemas/first_board_scoring_v1_4.json` | 首板评分 v1.4 冻结契约：`filters` = 过热（day 级 `max_board_height≥7`，reason `filter_overheat_max_board_height_ge_7`）+ 分散（`broad_u_concept_count≥3`，missing_policy=keep）；`selection` = `neutral_tiebreak`（`amount_yi` 降序 + `ts_code` 升序，每日 ≤2，`is_signal=false`，v1.4 不产出正向选股分数）；frozen_binding 绑定 v1 候选 `449f626` + manifest `108c205c...dce1f` + candidates `279731d0...` |
| `scripts/first_board_scoring_v1_4.py` | 首板评分 v1.4 离线可测计算模块（只读、无 IO）：`prepare_frame` → `apply_filters`（仅作用于 v1 合格行，reasons 以 `;` 拼接）→ `neutral_rank_and_cut` → `append_row_hash`（bool 空/NaN→0，提交 `eb33675` 修复口径）；共享 v1 模块未修改 |
| `scripts/build_first_board_scoring_v1_4_dry_run.py` | 首板评分 v1.4 只读构建器：输入 v1 候选冻结 CSV，无 `--apply`、无数据库连接；输出 `candidates.csv.gz` + audit/manifest；2026-08-11 提交 `eb33675` 全区间 dry-run 完成（pool 19,619 / eligible_v1 6,139 / 过滤 2,374（过热 1,341 / 分散 1,299）/ eligible_final 3,765 / top2 579 / 交易日 290 / 空仓日 76，数据库写入 0，manifest SHA-256 `06f6c5d5...eae1c`） |
| `scripts/verify_first_board_scoring_v1_4_dry_run.py` | 首板评分 v1.4 独立只读验收：从 v1 候选独立复算风险过滤/中性截断/逐行哈希（bool 空/NaN→0 与模块同口径，无 FutureWarning）/audit 勾稽，不信任清单声明；8 项测试通过 |
| `tests/test_first_board_scoring_v1_4_dry_run.py` | 已通过；13 项离线测试（契约绑定、bool 转换、过热日级范围、分散缺失保留、中性截断逐日/决胜、空合格池、行哈希幂等与空布尔=0 回归、输出契约） |
| `tests/test_verify_first_board_scoring_v1_4_dry_run.py` | 已通过；8 项验收器离线测试（合法通过 + 文件哈希/逐行哈希/复算/重复业务键/audit 计数/DB 声明/输入篡改拒绝；合成输入含空 `max_is_top3_u_member` 行） |
| `reports/first_board_scoring_v1_4_dry_run_20250116_20260728_eb33675d18ca_20260811_234011/` | 首板评分 v1.4 全区间 dry-run 产物；manifest SHA-256 `06f6c5d5...eae1c`；正式独立验收已于 2026-08-11 提交 `eb33675` 通过（冻结提交 `449f626`，逐行哈希/风险过滤/中性截断/业务键唯一全部通过，数据库写入 0）；证据见 `docs/FIRST_BOARD_SCORING_V1_4_EVIDENCE.md` |
| `docs/FIRST_BOARD_SCORING_V1_4_EVIDENCE.md` | 首板评分 v1.4 候选层证据报告（2026-08-11）：过滤移除 mean −0.82% / 胜率 43.01% 的亏损档（双因重叠 mean −1.94% 最差），保留池 3,765 笔 mean +0.58% / 胜率 46.44%（delta +0.54pp），top2 579 笔 mean +1.06%（描述性非信号）；空仓日 76 归因（仅过热 26 / 双因 49 / 无触发 1）；门禁预判 g1/g2 不可判定、g3 未过、g4/g5 通过；下一步 walk-forward v1.4 报告层实测 g1–g3 |
| `docs/WALK_FORWARD_V1_4_DESIGN.md` | walk-forward v1.4 报告层设计草案（2026-08-12）：候选基线切到 v1.4（`eb33675`，风险过滤 + 中性截断），执行层沿用 v1.2（`market_state_skip=["up"]`）；母样本 = eligible_final 3,765、Top1 = 中性截断第 1 名；滚动窗口去掉评分列，改为过滤作用面 `n_filter_*` + `amount_yi` Spearman（`corr_amount_yi`）；g1–g6 沿用 |
| `schemas/walk_forward_v1_4.json` | walk-forward v1.4 冻结契约：frozen_binding 指向 v1.4 候选产物（提交 `eb33675` + manifest `06f6c5d5...eae1c`）；pool_survey 新增 `filter_overheat`/`filter_dispersion`；rolling_windows 改为 16 列（窗口过滤计数 + corr_amount_yi，无评分列） |
| `scripts/walk_forward_v1_4.py` | walk-forward v1.4 离线可测计算模块：复用 v1 撮合/熔断/门禁/基准/母样本 + v1.2 `simulate_main_account`（市场状态空仓）；仅重写 `rolling_windows`（v1.4 口径，`corr_amount_yi` 为秩相关无 scipy 依赖，提交 `c0f7ed5`；母样本收益改从 `mother` 映射取值，提交 `85c7fd9`） |
| `scripts/run_walk_forward_v1_4_dry_run.py` | walk-forward v1.4 只读构建器：候选输入绑定 v1.4 产物（`first_board_scoring_v1_4_dry_run_..._eb33675d18ca_...`），只读事务 + 三表 SQL；2026-08-12 提交 `d8aac16` 全区间 dry-run 完成（eligible 3,765 / top2 579 / 可成交 108 / 市场空仓 121 日 / 熔断跳过 59 / 母样本 3,678 / 366 交易日，数据库写入 0，manifest SHA-256 `3eb579d2...d56e`） |
| `scripts/verify_walk_forward_v1_4_dry_run.py` | walk-forward v1.4 独立只读验收：pool_survey 无评分校验、过滤不变量（过滤行必被排除 + 原因含契约 reason）、分组绩效从 pool 自身 `sh_index_pct` 推导（候选报告无 market_summary）；trades 合法出口含 `d2_one_word_limit_down`/`held_over_no_price`（提交 `d8aac16`）、equity drawdown 舍入容差 1e-5（提交 `2214c6f`）；16 项测试通过 |
| `tests/test_walk_forward_v1_4_dry_run.py` | 已通过；29 项离线测试（含 `_safe_spearman` 秩相关正反用例、rolling_windows 空窗口、pool_survey 过滤列透传） |
| `tests/test_verify_walk_forward_v1_4_dry_run.py` | 已通过；16 项验收器离线测试（含 held-over D+2 一字跌停合法、drawdown 舍入容差、过滤 reason 不变量、候选 manifest 篡改拒绝） |
| `reports/walk_forward_v1_4_report_20250116_20260728_d8aac16fa23f_20260812_092947/` | walk-forward v1.4 全区间 dry-run 产物；manifest SHA-256 `3eb579d2...d56e`；正式独立验收已于 2026-08-12 提交 `2214c6f` 通过；对比结论见 `docs/WALK_FORWARD_V1_4_EVIDENCE.md` |
| `docs/WALK_FORWARD_V1_4_EVIDENCE.md` | walk-forward v1.4 对比报告（2026-08-12）：门禁 g1 mean −0.98% / median −3.69% 未过、g2 −66.63%（相对 v1.2 −44.82% 恶化）、g3 p10 −7.32% 未过、g4 通过、g5 首次失败（range 组 share 1.508）、g6 预判通过；母样本 mean +0.58% / median −0.55% / p10 −8.11%（v1.2 +0.04% / −0.82% / −8.48%）；`corr_amount_yi` |ρ| max 0.094 方向翻转（中性截断键无无意选股证据）；结论：过滤改善池质量、未改善 top1 成交期望，按 §10 不冻结真实资金，下一迭代在 3,765 母样本上重跑 v1.3 特征诊断 |
| `schemas/feature_diagnosis_v1_4.json` | v1.4 冻结契约（2026-08-12）：复用 v1.3 的 24 特征/窗口/分档/判定规则，输入改绑 v1.4 过滤后母样本；frozen_binding 指向 v1.4 候选 `eb33675` + walk-forward v1.4 报告 `d8aac16` + manifest `3eb579d2...d56e` + pool_survey `c3d470ce...d1a9` |
| `scripts/run_feature_diagnosis_v1_4_dry_run.py` | v1.4 只读构建器：输入绑定 v1.4 walk-forward `pool_survey.csv.gz`（复用 `scripts/feature_diagnosis.py` 计算模块未修改）；2026-08-12 提交 `061fcf5` 全区间完成（features 24 / level_a 0 / level_b 6 / 交易日 290，数据库写入 0，manifest SHA-256 `f51722c2...95b7`） |
| `scripts/verify_feature_diagnosis_v1_4_dry_run.py` | v1.4 独立只读验收：与 v1.3 验收器同口径，从 v1.4 pool_survey 独立复算 IC/分档/窗口/判定/逐行哈希；8 项测试通过；正式验收已于 2026-08-12 提交 `061fcf5` 通过 |
| `tests/test_feature_diagnosis_v1_4_dry_run.py` | 已通过；15 项离线测试 |
| `tests/test_verify_feature_diagnosis_v1_4_dry_run.py` | 已通过；8 项验收器离线测试 |
| `reports/feature_diagnosis_v1_4_20250116_20260728_061fcf54b118_20260812_100802/` | v1.4 全区间 dry-run 产物；manifest SHA-256 `f51722c2...95b7`；正式独立验收已于 2026-08-12 提交 `061fcf5` 通过；证据见 `docs/FEATURE_DIAGNOSIS_V1_4_EVIDENCE.md` |
| `docs/FEATURE_DIAGNOSIS_V1_4_EVIDENCE.md` | v1.4 过滤后母样本单特征诊断证据报告（2026-08-12）：A 级 0（v1.3 两个 A 级为过滤截断消耗掉级）、B 级 6（新晋 `prev_first_board_count`/`score_market`，`promotion_rate` z −4.824 最强）、评分参照列无区分度；按设计 §5，A 级 = 0 → 回策略前提审查（讨论终止/换赛道） |
| `scripts/run_walk_forward_dry_run.py` | walk-forward 只读构建器：绑定候选冻结件 `449f626`，输入候选 CSV + 三表只读 SQL，输出 pool_survey/rolling_windows/trades/equity/gates + audit/manifest；18 项测试通过；2026-08-09 提交 `887ed03` 全区间 dry-run 完成（eligible 6,139 / top2 614 / 可成交 114 / 母样本 5,987 / 366 交易日，数据库写入 0，manifest SHA-256 `075fdbb7...94ff`） |
| `tests/test_walk_forward_dry_run.py` | 已通过；18 项离线测试（哈希/一字板/公司行动/止损/熔断/空仓/双槽/母样本/滚动窗口/分组/门禁/基准） |
| `scripts/verify_walk_forward_dry_run.py` | walk-forward 独立只读验收：7 个产物逐行复算 row_hash、业务键唯一、撮合/熔断/空仓/sleeve 轮换/止损触发与保守成交价、equity 不变量、滚动窗口 16/16、分组 23/23、survey_summary 与母样本 Calmar、g1–g6 门禁、audit/manifest/候选清单哈希勾稽、数据库写入 0；12 项测试通过；预跑全部通过 |
| `tests/test_verify_walk_forward_dry_run.py` | 已通过；12 项验收器离线测试（合法通过 + 文件哈希/逐行哈希/重复业务键/交易与净值不变量/分组/门禁/audit 计数/清单声明/候选输入篡改拒绝） |
| `reports/walk_forward_v1_report_20250116_20260728_887ed03a3a8b_20260809_233516/` | walk-forward v1 全区间 dry-run 产物；manifest SHA-256 `075fdbb7...94ff`；正式独立验收已于 2026-08-10 提交 `efe0171` 通过；门禁预判 g1–g3 未过、g4–g6 通过 |
| `docs/WALK_FORWARD_V1_EVIDENCE.md` | walk-forward v1 门禁预判与 v1.1 触发证据（2026-08-10）：§10.2(5) 特征审查证据（总评分方向翻转、滚动窗口区分度近零、熔断跳过 205/322、市场状态与双槽分组、概念缺失、D6 诊断）、结论与待拍板 V1.1-D1–D5 |
| `docs/BOARD_LADDER_V2_DESIGN.md` | board_ladder v2（连板梯队候选层）设计（2026-08-12）：候选池板高扩展为三层（L1 首板 / L2 二板 / L3 三+四板合并，N ∈ [1,4]，5 板+ 排除仅作环境变量）+ 题材联合维度（仅诊断不参与排序）；B2-D1–D6 已拍板；B2-D7 市场情绪口径修正（`prev_first_board_count`/晋级率按 D-1 首板集合） |
| `schemas/board_ladder_v2.json` | board_ladder v2 契约：三层候选定义、板高解析规则、题材联合特征清单、中性截断 `max_candidates_per_day_per_layer=2`、frozen_binding 绑定事件层 `1c582f6` + 概念层 `cd2c8dc` + 竞价层 `0711cb4` 六文件哈希 |
| `scripts/board_ladder_v2.py` | board_ladder v2 离线可测计算模块：板高解析（`kpl_statuses_json`/`ll_up_stat`）、分层、候选池硬条件、每层每日中性截断排名 |
| `scripts/build_board_ladder_v2_dry_run.py` | board_ladder v2 只读构建器：三研究层冻结 CSV + 五表只读 SQL，输出 candidates/market_summary + audit/manifest；2026-08-12 提交 `99cc8b8` 全区间完成（pool 25,547 / eligible 6,085 / top2 1,376 / 交易日 366 / 空仓日 3，数据库写入 0，manifest SHA-256 `430742fc...b5279`） |
| `scripts/verify_board_ladder_v2_dry_run.py` | board_ladder v2 独立只读验收：逐行复算行哈希、业务键唯一、分层/板高一致性、决策时点、事件层板高交叉核对、市场摘要 D-1 首板数交叉核对、排除原因计数、audit/manifest 勾稽、数据库写入 0；12 项测试通过 |
| `tests/test_board_ladder_v2_dry_run.py` | 已通过；13 项离线测试（契约、板高解析、分层、候选池、每层每日排名截断） |
| `tests/test_verify_board_ladder_v2_dry_run.py` | 已通过；12 项验收器离线测试（合法通过 + 篡改/违规拒绝、板高与市场摘要事件层交叉核对） |
| `reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038/` | board_ladder v2 全区间 dry-run 产物；manifest SHA-256 `430742fc...b5279`；独立只读验收通过（冻结提交 `99cc8b8`）；证据见 `docs/BOARD_LADDER_V2_EVIDENCE.md` |
| `docs/BOARD_LADDER_V2_EVIDENCE.md` | board_ladder v2 候选层 dry-run 与独立验收证据（2026-08-12）：短区间 + 全区间口径、B2-D7 修正说明、实现期修复记录；下一步分层 walk-forward（每层独立 g1–g6）与题材交互诊断（H1–H4） |
| `schemas/theme_joint_diagnosis_v1.json` | 题材联合诊断 v1 契约（2026-08-14）：frozen_binding 绑定 v2 候选 `99cc8b8` + v1.4 pool `d8aac16` 六文件哈希；H1–H4 假设方向登记；主 12 + 敏感性 12 假设检验（Welch t + BH-FDR）、A/B/none 门禁（z/同号窗/单调/缺失率）、18 行 H1×H2/H3/H4 交互 |
| `scripts/theme_joint_diagnosis.py` | 题材联合诊断 v1 计算模块：三层母样本（L1=v1.4 母样本左联 v2 题材、L2/L3=v2 合格行 D+1 竞价净收益）、theme_missing_split/v2_raw 双语义、诊断/分档/窗口/检验/交互全量计算 |
| `scripts/build_theme_joint_diagnosis_dry_run.py` | 题材联合诊断 v1 只读构建器：纯离线（不连库、无 --apply），输出 sample/feature_diagnosis/feature_buckets/window_ic/hypothesis_tests/interactions + audit/manifest；2026-08-14 全区间完成（sample 4,387 / diagnosis 21 / level_a=1 / tests 24 / 交互 18 / 交易日 352，数据库写入 0） |
| `scripts/verify_theme_joint_diagnosis_dry_run.py` | 题材联合诊断 v1 独立只读验收：逐行复算行哈希、样本逐值、诊断（IC/方向/分档/窗口/等级）、24 行检验（FDR + gate/robust/conflict）、18 行交互、audit/manifest 勾稽；与模块口径逐项对齐 |
| `tests/test_theme_joint_diagnosis_dry_run.py` | 已通过；10 项离线测试（契约结构、层样本双语义、题材缺失掩码、Welch/BH-FDR/betainc、行哈希、端到端 build_all） |
| `reports/theme_joint_diagnosis_v1_20250116_20260728_f8a76409d328_20260814_104413/` | 题材联合诊断 v1 全区间 dry-run 产物；manifest SHA-256 `1721e5ac...91fb89`；独立只读验收通过（报告提交 `f8a7640`、验收提交 `fddffc0`）；证据见 `docs/THEME_JOINT_DIAGNOSIS_V1_EVIDENCE.md` |
| `scripts/rotation_momentum_precheck.py` | 资金轮动 × 大盘状态 离线预判（2026-08-16，O3 第一轮，只读）：题材/行业主力净流入排名 → 次日板块动量/涨停密度/首板次日收益、个股资金确认、Top10 题材首板组合模拟；聚合下沉 PG SQL（题材-日 38 万行/首板 2.3 万行），成本 20bp/一字板/公司行动口径与 S2 一致 |
| `scripts/reversal_dragon_precheck.py` | 资金反转 × 龙虎榜 离线预判（2026-08-16，O3 第二轮，只读）：首板净流入反转 × 市值/成交额三分位控制；龙虎榜 net_buy → 次日（B1 双边 40bp）、首板∩龙虎榜（B2 20bp）、综合线 |
| `docs/REVERSAL_DRAGON_PRECHECK.md` | 资金反转×龙虎榜预判设计+证据（2026-08-16）：A 级候选=净流入反向（跨市值/成交额稳健，非小市值效应）；否定登记=龙虎榜 net_buy 正向（上榜追涨全负、首板∩上榜显著更差）；登记簿 §5 |
| `docs/ROTATION_MOMENTUM_PRECHECK.md` | 资金轮动预判设计+证据（2026-08-16）：结论 A 级=0（板块级/个股级净流入均无正向预测力，个股呈反转 +0.95% vs +1.78%），否定"资金流追涨"假设链；未验证方向登记簿（资金流反转确认/龙虎榜 net_buy/多日累计/换手量比/大盘×反转） |
| `docs/THEME_JOINT_DIAGNOSIS_V1_DESIGN.md` | 题材联合交互诊断 v1 设计（2026-08-14）：H1 龙头/H2 扩散/H3 梯队/H4 高度差假设登记、双语义敏感性（theme_missing_split 主 / v2_raw）、A/B/none 门禁、交互探索口径、纯离线边界 |
| `docs/THEME_JOINT_DIAGNOSIS_V1_EVIDENCE.md` | 题材联合诊断 v1 dry-run 与独立验收证据（2026-08-14）：**无 robust A 级正信号**（L1 H3 主口径 A 级 p=0.0035、v2_raw 敏感性 p=0.0996 证伪；L2 H4 弱方向 p=0.121）→ B2-D9 未触发、M4 ✅、进入 M5 中性对照 |
| `schemas/walk_forward_v2.json` | walk-forward v2 冻结契约（2026-08-14）：frozen_binding 指向 v2 候选 `99cc8b8` + manifest `430742fc...b5279`；窗口 60/20、执行/门禁同 v1.2/v1.4 冻结值；8 张输出（含 hypothesis_lines），每张带 layer |
| `scripts/walk_forward_v2.py` | walk-forward v2 离线可测计算模块：三层连板池分层回放（每层独立账户 g1–g6），主口径中性基线 + L1 H3 / L2 H4 预登记描述性对照线；`simulate_line` 空线守卫（提交 `253bb0e`）；复用 v1/v1.2 撮合/熔断/基准，只读引用不修改冻结件 |
| `scripts/run_walk_forward_v2_dry_run.py` | walk-forward v2 只读构建器：候选输入绑定 v2 产物（`board_ladder_v2_dry_run_..._99cc8b861226_...`）+ daily_price/index_daily 只读 SQL；2026-08-14 提交 `253bb0e` 全区间 dry-run 完成（eligible 6,085 / top2 1,376 / 主交易 801 / 可成交 202 / 市场空仓 384 / 熔断跳过 212 / 366 交易日，数据库写入 0，manifest SHA-256 `7950021d...6b6e`）；gates 落盘注入 layer（提交 `253bb0e`） |
| `scripts/verify_walk_forward_v2_dry_run.py` | walk-forward v2 独立只读验收：layer×line 独立复算、8 张产物逐行哈希/业务键、撮合与熔断、滚动窗口/分组/门禁/对照线、audit 勾稽；真实数据触发 3 处口径修正（提交 `527d131`：`VALID_PRIMARY_SOURCES` 补 `kpl_list_unconfirmed`、`one_word_limit_down_unsellable` 按 D+1 一字跌停入口标记不判出口、g3 p10 改 pandas 分位逐位一致） |
| `tests/test_walk_forward_v2_dry_run.py` | 已通过；19 项离线测试（分层候选/母样本合成/空线守卫/D+1 一字跌停入口/滚动窗口/gates layer/对照线统计等） |
| `tests/test_verify_walk_forward_v2_dry_run.py` | 已通过；11 项验收器离线测试（合法运行 + 篡改/违规拒绝，夹具含 kpl_list_unconfirmed 与 D+1 一字跌停入口行） |
| `reports/walk_forward_v2_report_20250116_20260728_253bb0e9ff9a_20260814_115955/` | walk-forward v2 全区间 dry-run 产物；manifest SHA-256 `7950021d...6b6e`；独立只读验收通过（报告提交 `253bb0e`、验收提交 `527d131`）；结论：三层 g1/g2/g3/g5 全不过 → O4/S-D2 回前提审查或转 O3；证据见 `docs/WALK_FORWARD_V2_EVIDENCE.md` |
| `docs/WALK_FORWARD_V2_DESIGN.md` | walk-forward v2 报告层设计（2026-08-14）：候选基线切换 v2 三层连板池、执行层沿用 v1.2 冻结参数、对照线预登记（中性基线主 + L1 H3 / L2 H4 描述）、输出契约与数据质量披露 |
| `docs/WALK_FORWARD_V2_EVIDENCE.md` | walk-forward v2 dry-run 与独立验收证据（2026-08-14）：三层门禁 g1/g2/g3/g5 全不过（可成交 202 均值为负、最大回撤 −48% ~ −60%、p10 −7.57% ~ −12.52%）、对照线同为负、实现/验收修复记录；下一步 O4/S-D2 |
| `schemas/walk_forward_v3.json` | walk-forward v3 冻结契约（2026-08-15）：frozen_binding 绑 v2 候选 `99cc8b8` + manifest `430742fc...b5279`、M5 基线 `253bb0e` + manifest `7950021d...6b6e`；新增 `filters.v1_4`（过热日 `max_board_height>=7` 空仓 + 分散 `broad_u_concept_count>=3` 剔除，缺失不填充）与 `control_lines.d2_open_exit`（D+2 开盘卖描述性对照线，不判门禁）；8 张输出（含 hypothesis_lines 九行） |
| `scripts/walk_forward_v3.py` | walk-forward v3 离线可测计算模块：`apply_v1_4_filters`（与 v1.4 同语义）、`neutral_rank_and_cut`（过滤后层内 `amount_yi` 降序+`ts_code` 升序 top2）、`simulate_line_v3`（main 走 v1.2 引擎、d2_open_exit 独立 D+2 开盘出口引擎）、`rolling_windows_v3`（含 n_filter_*）、`m5_baseline_stats`（引用 v2 报告 CSV 不重跑） |
| `scripts/run_walk_forward_v3_dry_run.py` | walk-forward v3 只读构建器：候选/基线双绑定 + 三表只读 SQL；2026-08-15 提交 `08c5634` 全区间 dry-run 完成（eligible 6,085→3,740 / top2 1,014 / 主交易 595 / 可成交 205 / D+2 开盘 207 / 366 交易日，数据库写入 0，manifest SHA-256 `7f977c7a...05c4`）；短区间冒烟 `20250116_20250127`（8 交易日，候选绑定全区间，不纳入正式验收） |
| `scripts/verify_walk_forward_v3_dry_run.py` | walk-forward v3 独立只读验收：8 张产物逐行哈希/业务键、过滤与中性截断对冻结候选复算、撮合与熔断、滚动窗口/分组/门禁/对照线、audit 勾稽；真实数据触发 1 处口径修正（提交 `78cce3b`：`overheat_days` 改按 `filter_overheat` 行去重交易日，与构建器一致，原 `excluded=="False"` 口径恒为 0） |
| `tests/test_walk_forward_v3_dry_run.py` | 已通过；15 项离线测试（契约冻结绑定、过热日/分散过滤语义、中性截断、双线模拟、滚动窗口过滤计数、M5 基线引用等） |
| `tests/test_verify_walk_forward_v3_dry_run.py` | 已通过；9 项验收器离线测试（合法运行 + 篡改/违规拒绝 + 过热日 survey_summary 口径回归，提交 `78cce3b`） |
| `reports/walk_forward_v3_report_20250116_20260728_08c5634ca079_20260815_100815/` | walk-forward v3 全区间 dry-run 产物；manifest SHA-256 `7f977c7a...05c4`；独立只读验收通过（报告提交 `08c5634`、验收提交 `78cce3b`）；结论：三层 g1/g2/g3 全不过（L2/L3 另加 g5）→ 按 S-D2 终止连板/竞价赛道转 O3；证据见 `docs/WALK_FORWARD_V3_EVIDENCE.md` |
| `docs/WALK_FORWARD_V3_DESIGN.md` | walk-forward v3 设计（2026-08-15）：v2 三层池 + v1.4 已验证过滤前提扩展、V3-A/V3-B 拍板登记、离线预判（过滤后母样本三层转正）、门禁与退出（三层全不过 → S-D2 转 O3，不再开 v4） |
| `docs/WALK_FORWARD_V3_EVIDENCE.md` | walk-forward v3 dry-run 与独立验收证据（2026-08-15）：三层 g1/g2/g3 全不过（可成交 205 均值为负 −1.02% ~ −1.56%、最大回撤 −44.7% ~ −50.5%）、过滤归因（过热 75 日/分散 1,270 行）、D+2 开盘卖对照线全负（否定"M5 亏损来自 D+2 持有"）、验收修复记录（`78cce3b` overheat_days 口径）；下一步 S-D2 转 O3 |
| `schemas/walk_forward_s2.json` | 连板清扫 S2 冻结契约（2026-08-15）：frozen_binding 绑 v2 候选 `99cc8b8` + manifest `430742fc...b5279`；选择 `theme_leader`（题材领涨，无截断）；执行 T 日 `up_limit` 排队买入 → T+1 卖（v1.2 纪律 + 市场状态空仓）；`adj_policy=symmetric_raw_fallback`（U13 强制，禁止 v1–v3 单侧兜底）；`filters.s2_overheat`（`max_board_height>=7` 日级空仓）；`control_lines.no_overheat/t1_open_exit`；弹性门禁 `gates.elastic` e1–e6；7 张输出 |
| `scripts/walk_forward_s2.py` | 连板清扫 S2 离线可测计算模块：`apply_overheat_filter`（只写 `filter_overheat` 不改 `excluded`）、`mark_selection`（题材领涨行全部 rank=1/is_top2=True）、`_adj_pair`（对称兜底，U13）、`s2_mother_map`（复刻预判 simulate）、`simulate_s2_account`（T 日打板双槽回放，T+1 止损/收盘卖）、`elastic_stats`/`compute_gates_elastic`（e1–e6）、`hypothesis_lines_stats_s2` |
| `scripts/run_walk_forward_s2_dry_run.py` | 连板清扫 S2 只读构建器：读 v2 冻结候选 `theme_leader` + 三表只读 SQL；写 `reports/walk_forward_s2_report_...`（audit/manifest，0 写库）；短区间/全区间 dry-run 待用户执行（沙箱无法连 PostgreSQL） |
| `scripts/verify_walk_forward_s2_dry_run.py` | 连板清扫 S2 独立只读验收：7 张产物逐行哈希/业务键、题材领涨+过热对冻结候选重放、trades×pool 决策标志交叉核对（按 v1.2 冻结优先顺序：熔断/mskip 占位不逐标志比对）、弹性门禁重算、hypothesis_lines/group/survey_summary 重算、audit 勾稽；真实数据修复：`adj_symmetric_raw` 移出 trades disqualifying（U13 数据质量标记）、survey_summary `replace("", None)` 消除降级警告 |
| `tests/test_walk_forward_s2_dry_run.py` | 已通过；25 项离线测试（契约冻结绑定、题材领涨选择、对称 adj 兜底、过热过滤、双槽回放/熔断、弹性门禁 e1–e6、空候选+空仓分支回归、对照线等） |
| `tests/test_verify_walk_forward_s2_dry_run.py` | 已通过；13 项验收器离线测试（合法运行 + 篡改/违规拒绝 + 候选重放回归 + executable 容忍 adj_symmetric_raw + cb-skip/mskip 优先顺序） |
| `docs/WALK_FORWARD_S2_DESIGN.md` | 连板清扫 S2 完整引擎设计（2026-08-15）：主口径 vs v3/M5、离线预判（题材领涨母样本 +1.05%/PF 1.508，L1 +1.69%/PF 2.06）、对照线预登记、工具链、弹性门禁 e1–e6 与退出（全不过 → 强化 S-D2 / 改写 U1）、S2-A/B/C 拍板登记、执行计划（已跑 dry-run） |
| `docs/WALK_FORWARD_S2_EVIDENCE.md` | 连板清扫 S2 证据（2026-08-15）：全区间 dry-run（报告 `28a9403`，manifest `d20b3a2f...b7a6`）；**L1 主口径可成交层首次转正**（107 笔，+0.63%/PF 1.34/胜率 57.9%，弹性门禁 5/6，唯一未过 e3 盈亏比 0.972），L2/L3 负且样本不足 → 不冻结 M6、触发 U1 改写；t1_open_exit 描述性对照 L1 +1.44%/PF 3.68；验收器真实数据修复记录 §4 |
| `docs/S2_INTERACTION_U1_DESIGN.md` | U1 情绪×特征交互诊断设计（2026-08-15）：打板时点口径 8 个预登记特征 F1–F8（题材领涨/top3/扩散/首封早/开板0次/封单强/板层L1/成交额大），主效应 Welch z + BH-FDR q=0.1，情绪 3 档条件效应网格（探索性），判定 A/B/无证据 |
| `docs/S2_INTERACTION_U1_EVIDENCE.md` | U1 证据（2026-08-15）：BH-FDR 通过 6/8；**A 级 5 特征**（题材领涨 +1.25%/top3 +0.63%/首封早 +0.68%/封单强 +1.02%/板层 L1 +1.30%，情绪 3 档同号），最强 F6 封单强/F7 板层 L1（三档全显著全正）；B 级 F3 扩散；无证据 F5 开板/F8 成交额；下一步=S2 线内叠加选择层正式引擎 |
| `scripts/s2_interaction_precheck.py` | U1 只读离线预判：复用 S2 打板时点 simulate + v2 候选后联 `ll_open_times/limit_amount_ratio/amount_yi`；主效应表 + 交互网格 + 不过热敏感性；纯函数（Welch z/BH-FDR）离线验证通过 |
| `schemas/walk_forward_s2_1.json` | S2+选择层冻结契约（U1 正式引擎，2026-08-15）：绑定与 S2 同源（v2 候选 `99cc8b8` + manifest `430742fc...b5279`，`theme_leader` 基线）；`selection_layers` main/sel_f6（封单强 `limit_amount_ratio>=0.055595`）/sel_f4（首封早 `ll_first_time<=111039.0`）/sel_f2（退化登记：题材领涨 334/334 蕴含 top3），阈值 = v2 冻结合格行中位；执行/门禁/对照线完全复用 S2 |
| `scripts/walk_forward_s2_1.py` | S2+选择层离线可测计算模块（薄封装）：`apply_selection`（冻结阈值叠加 sel_f6/sel_f4 布尔）、`line_candidates`（main/sel_f6/sel_f4 逐线候选拆分）、复用 S2 `simulate_s2_account`/`compute_gates_elastic`（每层每线独立 e1–e6） |
| `scripts/run_walk_forward_s2_1_dry_run.py` | S2+选择层只读构建器：干净工作树校验 + 冻结绑定；写 `reports/walk_forward_s2_1_report_...`（audit/manifest，0 写库）；输出 7 张 CSV（pool_survey 增 `sel_f6/sel_f4` 列、gates 增 `line` 维、hypothesis_lines 5 条线）；修复：`fd50df1` 补 `executable_by_line` 初始化 |
| `scripts/verify_walk_forward_s2_1_dry_run.py` | S2+选择层独立只读验收：7 张产物逐行哈希/业务键、选择层重放（冻结 CSV 中位交叉核对）、撮合熔断、门禁重算、对照线一致性；修复：`7bce807` 路径改指 S2_1 文件（报告无需重跑） |
| `tests/test_walk_forward_s2_1_dry_run.py` | 已通过；10 项离线测试（契约绑定、阈值在冻结 CSV 复现、theme_leader→top3 蕴含、选择层边界、line_candidates 拆分、过热+选择叠加等） |
| `tests/test_verify_walk_forward_s2_1_dry_run.py` | 已通过；15 项验收器离线测试（合法运行 + 篡改/违规拒绝 + 中位锚点失配拒绝） |
| `docs/WALK_FORWARD_S2_1_DESIGN.md` | S2+选择层设计（2026-08-15）：定位（U1 A 级特征逐线叠加、单变量纪律）、冻结绑定、选择层表、判定/退出（全过 → M6 候选）、产物与验收 |
| `docs/WALK_FORWARD_S2_1_EVIDENCE.md` | S2+选择层证据（2026-08-15）：全区间 dry-run（报告 `fd50df1`，manifest `46626feb...d1d3`）；**L1 sel_f4（首封早）e1–e6 全过**（71 笔，+1.14%/PF 1.618/盈亏比 1.054/回撤 −17.6%，相对 main +0.63%/PF 1.339/e3 0.972 三向改善）→ **清扫以来首个 M6 前向模拟候选**；sel_f6（封单强）5/6（盈亏比 0.674）→ 成交层否定登记；L2/L3 样本不足不判；t1_open_exit 升主口径待拍板 |
| `reports/walk_forward_s2_report_20250116_20260728_28a9403f3c3b_20260815_143250/` | 连板清扫 S2 全区间 dry-run 产物；manifest SHA-256 `d20b3a2f...b7a6`；独立只读验收（提交 `8bc345c`）通过；证据见 `docs/WALK_FORWARD_S2_EVIDENCE.md` |
| `reports/walk_forward_s2_report_20250116_20250127_28a9403f3c3b_20260815_143011/` | 连板清扫 S2 短区间冒烟产物（8 交易日，L1 eligible=4/executable=4；候选绑定全区间，不纳入正式验收） |
| `reports/walk_forward_s2_1_report_20250116_20260728_fd50df186cc1_20260815_174840/` | S2+选择层全区间 dry-run 产物；manifest SHA-256 `46626feb...d1d3`；独立只读验收（提交 `7bce807`）通过；证据见 `docs/WALK_FORWARD_S2_1_EVIDENCE.md` |
| `reports/walk_forward_s2_1_report_20250116_20250127_fd50df186cc1_20260815_174504/` | S2+选择层短区间冒烟产物（8 交易日，L1 eligible=4/executable=4，sel_f6/sel_f4 各 3 笔；不纳入正式验收） |
| `schemas/walk_forward_s2_2.json` | S2-2 退出口径升级契约（2026-08-15）：绑定与 S2/S2_1 同源（v2 候选 `99cc8b8` + manifest `430742fc...b5279`）；`execution.exit_policy=t1_open`（主判定线 T+1 开盘卖无盘中止损）；`control_lines.t1_close_exit`（原 S2 主口径复现，描述性对照）；选择层/门禁/过滤复用 S2_1 |
| `scripts/walk_forward_s2_2.py` | S2-2 计算模块：`_simulate_s2_account_v2`（拷贝 v1 仅反置出口分支：`t1_close_exit`→止损/收盘卖，其余→开盘卖）、`simulate_s2_account`（市场状态空仓封装）、`hypothesis_lines_stats_s2_2`；S2/S2_1 冻结件不改一字 |
| `scripts/run_walk_forward_s2_2_dry_run.py` | S2-2 只读构建器：干净工作树校验 + 冻结绑定；输出 7 张 CSV 与 S2_1 同构（`t1_close_exit` 线取代 `t1_open_exit`）；audit/manifest 0 写库 |
| `scripts/verify_walk_forward_s2_2_dry_run.py` | S2-2 独立只读验收：逐行哈希/业务键/选择层重放（冻结 CSV 中位交叉核对）/撮合熔断（出口不变量：main/sel_f6/sel_f4/no_overheat 可成交行必须 `d1_open`，t1_close_exit 必须 `d1_close`/`stop_loss`）/净值/门禁重算/trades×pool 交叉核对 |
| `tests/test_walk_forward_s2_2_dry_run.py` | 已通过；11 项离线测试（契约 exit_policy、线登记、阈值复现、选择层、**主判定线 d1_open vs t1_close_exit 止损对照**等） |
| `tests/test_verify_walk_forward_s2_2_dry_run.py` | 已通过；15 项验收器离线测试（合法运行 + 篡改/违规拒绝 + 出口不变量） |
| `docs/WALK_FORWARD_S2_2_DESIGN.md` | S2-2 设计（2026-08-15）：出口升级动机（S2_1 §5 待拍板②）、线结构（三线开盘卖判门禁 + t1_close_exit 对照）、判定/退出、诚实边界（事后选择 → M6 唯一样本外验证） |
| `docs/WALK_FORWARD_S2_2_EVIDENCE.md` | S2-2 证据（2026-08-15）：全区间 dry-run（报告 `5095c78`，manifest `8ab9d6a4...1f35`）；**L1 三线 e1-e6 全过**（main +1.44%/PF 3.682、sel_f6 +1.44%/PF 3.266、sel_f4 +1.65%/PF 4.583/回撤 −2.4%）；**sel_f6 成交层否定撤销（出口依赖）**；t1_close_exit 与 S2 主基线逐值一致；M6 候选更新为 sel_f4×开盘卖 或 main×开盘卖 |
| `docs/STRATEGY_LINES.md` | 策略台账（2026-08-17 起维护，单一入口）：现役两条策略（M6 v2 冻结 / S2-6 A线 前向）判定线·空仓·买卖点·前向判据、研究线证据结论、硬边界（冻结/封口/否定登记）、研究纪律、每日操作入口；策略线任何变化必须同步本页 |
| `docs/M6_FORWARD_SIM_DESIGN.md` | M6 前向模拟设计（2026-08-15，用户拍板冻结 **main × T+1 开盘卖** L1）：通过/失败判据（e1–e6 前向复算 + g6 实际成交偏差 ≤ 阈值）、每日流程（run_daily → run_m6_daily 一键明日策略 → 9:25 预案 → T+1 开盘卖）、§3.5 9:25 预案表（分支→动作→记录）、记录表 schema（trades/daily_log/equity）、预算（≥2 个自然月，上限 6 个月）与退出纪律、U3 真实竞价价衔接 |
| `reports/walk_forward_s2_2_report_20250116_20260728_5095c7834f39_20260815_182636/` | S2-2 全区间 dry-run 产物；manifest SHA-256 `8ab9d6a4...1f35`；独立只读验收（提交 `5095c78`）通过；证据见 `docs/WALK_FORWARD_S2_2_EVIDENCE.md` |
| `reports/walk_forward_s2_2_report_20250116_20250127_5095c7834f39_20260815_182429/` | S2-2 短区间冒烟产物（8 交易日，L1 eligible=4/executable=4，sel_f6/sel_f4 各 3 笔；不纳入正式验收） |
| `reports/walk_forward_s2_3_report_20250116_20260728_79fc3cde39c5_20260816_164631/` | S2-3 全区间 dry-run 产物；manifest SHA-256 `ce898199...b5aa29`；独立只读验收（提交 `79fc3cd`）通过；证据见 `docs/WALK_FORWARD_S2_3_EVIDENCE.md` |
| `reports/walk_forward_s2_3_report_20250116_20250127_79fc3cde39c5_20260816_164601/` | S2-3 短区间冒烟产物（8 交易日，L1 eligible=4/main=3 笔、q2/q2_top40 空；不纳入正式验收） |
| `schemas/walk_forward_s2_3.json` | S2-3 选择层升级契约（2026-08-16）：绑定与 S2 系列同源（v2 候选 `99cc8b8` + manifest `430742fc...b5279`）；池 = L1 `theme_leader`（M6 v2 判定线同池）；`selection` 只保留 Q2（`q2`=换手≥当日合格行中位 / `q2_top40`=前40%，冻结候选 CSV 特征、无数据库依赖），反转/量比/炸板/晋级预检否定不实现；`lines` main/q2/q2_top40 判 e1–e6（T+1 开盘卖），no_overheat/t1_close_exit 描述；`filters.s2_overheat`（`max_board_height>=7` 日级空仓） |
| `scripts/walk_forward_s2_3.py` | S2-3 计算模块：`add_selection_features`（Q2 由冻结 CSV 按日合格行分位复现，写 `to_med/to_pct/q2/q2_top40`）、`apply_selection`（sel_main/sel_q2/sel_q2_top40）、`line_candidates`（`t1_close_exit` 描述线也加 `sel_main`）、复用 S2-2 `_simulate_s2_account_v2`/门禁；S2 系列冻结件不改一字 |
| `scripts/run_walk_forward_s2_3_dry_run.py` | S2-3 只读构建器：池 = L1 题材领涨；`load_theme_leaders` 先全量加 Q2 特征再筛池（分位口径与预检一致）；干净工作树校验 + 冻结绑定；输出 7 张 CSV 与 S2_2 同构（pool_survey 增 Q2 列）；audit/manifest 0 写库 |
| `scripts/verify_walk_forward_s2_3_dry_run.py` | S2-3 独立只读验收：逐行哈希/业务键/Q2 重放（冻结 CSV 分位交叉核对，锚点失配拒绝）/撮合熔断（出口不变量：main/q2/q2_top40/no_overheat 可成交行必须 `d1_open`，t1_close_exit 必须 `d1_close`/`stop_loss`）/净值/门禁重算/trades×pool 交叉核对；`max_board_height` 按日统一（366 日 0 例外） |
| `tests/test_walk_forward_s2_3_dry_run.py` | 已通过；12 项离线测试（契约绑定、Q2 分位在冻结 CSV 复现、锁死 base=135/q2=66/q2_top40=52、选择层边界、过热+Q2 叠加、空候选分支等） |
| `tests/test_verify_walk_forward_s2_3_dry_run.py` | 已通过；15 项验收器离线测试（合法运行 + 篡改/违规拒绝 + Q2 锚点失配拒绝 + 出口不变量） |
| `docs/WALK_FORWARD_S2_3_DESIGN.md` | S2-3 设计（2026-08-16）：选择层预检结论（Q2 唯一正向、梯度单调、其余否定登记；翻倍口径留 S2-4）、线结构（main/q2/q2_top40 判门禁 + no_overheat/t1_close_exit 描述）、判定/退出（全过 → M6 判定线升级候选）、诚实边界（阈值全样本冻结、不调参） |
| `scripts/s2_position_precheck.py` | S2 位置形态只读预检（2026-08-16，提交 `bea874d`）：T-1 收盘可观测 7 特征（距前60/120日高、前5/20日涨幅、近60日价格分位、MA20/60 乖离，前复权 adj_close）；M6 v2 口径（T+1 开盘卖 20bp、v2 空仓、一字板排除）；输出母样本/base 三分位、盈利 vs 亏损笔分离、base 叠加有利侧门禁 e1–e6、月度一致性、福日电子案例标注；结论=高位强势首板更好（price_pct_60 高 档 +2.43%/胜率 80% vs 低 档 +0.50%/胜率 33.3%），21 条叠加线全卡 e5（24–25<30），不立项 S2-5 |
| `docs/S2_POSITION_PRECHECK.md` | S2 位置形态预检设计 + 结论登记（2026-08-16）：用户"高位站岗"直觉被否定（福日电子 20260716 实为低位超跌反弹，price_pct_60=0）；方向"高位>低位"登记，样本不足未立项；M6 前向为唯一验证路径 |
| `scripts/s2_buypoint_precheck.py` | S2 买点赛道只读预检（2026-08-16，0 写库）：同一批 T 日涨停事件（M6 v2 空仓）对比 3 买点（T 日 up_limit 排队买 b0 / T+1 9:25 竞价买 b1（`raw_stk_auction.price`）/ T+1 开盘买 b2）× T+1 收盘卖，非一字板同批直接横比 + b0→T+1 开盘 M6 参照；b0 跨日腿 U13 对称 adj，b1/b2 同日原始价；观察 bid_at_limit（竞价即涨停买不进风险）/竞价折价（auction/open−1）/T+1 一字板占比；4 样本线（母样本/base/L1+首封早+反转30%/L2∪L3）+ base 月度一致性 + 含 T 日一字板全样本解锁量；离线冒烟 7 场景全过 |
| `docs/S2_BUYPOINT_PRECHECK.md` | S2 买点赛道预检设计 + 结论登记（2026-08-16，跑批 `f0795c2`）：**买点赛道封口**——b0（T 日涨停排队买）全线碾压 b1（T+1 竞价买）/b2（T+1 开盘买）（base 线 +1.69% vs +0.12%/−0.16%），T+1 追买=接盘（T+1 高开即情绪顶点）；竞价折价≈0 机制不存在；最优组合=T 日涨停排队买+T+1 开盘卖（M6 v2 口径 A），速翻倍继续只能换赛道 |
| `scripts/s2_exit_precheck.py` | S2 退出口径只读预检（2026-08-16，S2-4 前置，0 写库）：同一批 S2 打板时点样本（T 日 up_limit 买 20bp、一字板排除、CA 跳过、U13 对称 adj、M6 v2 空仓，行情取到 20260814 保证 T+5）上对比 7 退出口径（t1_open/t1_close/t2_close/t5_close/break_next_open 断板次日开盘上限 T+5/trail10 最高收盘回撤10%上限 T+5/half_split T+1 半仓+剩余断板次日开盘）× 4 样本线（母样本/base M6 v2/L1+首封早+反转30% 翻倍候选/L2∪L3 连板否定参照）；翻倍口径统计（几何/算术/右尾捕获/胜率/盈亏比/等权回撤）；报告层=全样本 t1_open 参照 + adj 完整子集（7 出口同一行集横比）+ Δ 几何（相对同集 t1_open）+ Δ 矩阵；U13 修复两轮（k==1 任一侧缺失 → 两侧原始价，多日腿全程有效 adj 否则截断）；离线冒烟 7 场景全过 |
| `scripts/s2_cond_exit_precheck.py` | S2 条件退出只读预检（2026-08-17，0 写库，快速历史预检）：回答"T+1 高开/开盘即涨停是否该持有"——同批 S2 打板样本（M6 v2 空仓 + 一字板排除 + U13 对称 adj）上对比 8 变体（V0 t1_open 基准 / V1 高开≥2/3/5% / V2 开盘即涨停 / V3 并集，触发则持有至 T+2 开盘卖否则 T+1 开盘卖，决策仅用 9:25 竞价可知信息）× 4 样本线（母样本/base/L1+首封早+反转30% 翻倍候选/L2∪L3 否定参照）；adj 完整子集横比 Δ几何/右尾/回撤/持有笔数 + 翻倍候选线月度一致性（V0 vs V3(2%)）；只报告不立项；`simulate_rows` 追加 `t1_open_pct`/`t1_at_limit`/`t2_open`（向后兼容，原 7 出口列不变） |
| `docs/S2_COND_EXIT_PRECHECK.md` | S2 条件退出预检设计 + 结论登记（2026-08-17 跑批完成）：**翻倍候选线上 V1(2%) 高开≥2%→持有至 T+2 开盘卖通过探索性判定线**（Δ+0.51pp/右尾 40.9%→58.2%/回撤 −14.8%/月度 7/10），登记「速翻倍候选条件退出」，V3≡V1（开盘即涨停缺口必≥5%）；base 线全部 V1 变体差于 V0、M6 v2 冻结口径不动；母样本/L2∪L3 无稳定增益；**用户已拍板（2026-08-17）：A线前向并行记账 V1(2%)（s26/trades.csv cond_* 列）** |
| `tests/test_s2_cond_exit_precheck.py` | 已通过；11 项离线测试：条件分支（高开阈值/涨停/并集/t2 缺失回退/t1 缺失跳过）、simulate_rows 新字段、U13 单侧缺失原始价兜底、多日腿缺失截断、原 7 出口列保留、条件退出作用于模拟行 |
| `docs/S2_EXIT_PRECHECK.md` | S2 退出口径预检设计 + 结论登记（2026-08-16，跑批 `f592e7b`）：**退出口径维度封口，不立项 S2-4**——trail10（让利润奔跑首选）全线不敌 t1_open；t2_close 在翻倍候选线 Δ+0.83pp/右尾改善但等权回撤 −52.5% 超放宽上限且月度一致性未验证；base 全部变体不敌 t1_open，L2∪L3 任何退出救不回；登记"T+1 开盘卖是 S2 打板时点下最优退出"，速翻倍继续=换买点/换赛道；U13 两轮单侧兜底修复记录 |
| `scripts/s2_selection_precheck.py` | S2 选择层只读预检诊断（2026-08-16，366 交易日）：M6 v2 base 复现 73 笔 +1.70%/PF 4.78/e1–e6 全过；8 特征 + 反转/量比/换手/炸板/晋级逐线叠加门禁；Q2 梯度单调（前40% +1.94%/PF 5.38/回撤 −3.1%）；否定登记 R1/R2/Q1/W1/W2 与组合叠加；翻倍口径登记 L1+首封早+反转30% 与 L2∪L3 连板全；`vol_ratio` 列含字符串脏值需 `to_numeric` 后再算中位 |
| `docs/WALK_FORWARD_S2_3_EVIDENCE.md` | S2-3 证据（2026-08-16）：全区间 dry-run（报告 `79fc3cd`，manifest `ce898199...b5aa29`）；**q2 线 e1–e6 全过**（36 笔 +1.89%/PF 4.73/回撤 −1.8%，相对 main 71 笔 +1.65%/PF 4.58/回撤 −2.4% 三向改善，main 与 M6 v2 证据逐笔一致）；q2_top40（29 笔 +1.97%/PF 5.30/回撤 −1.4%）仅 e5 未过（29<30）；月度一致性（q2 10 月/8 正 vs main 13 月/10 正，q2 空窗月更多）；结论与待拍板（main 维持 + signals_q2 并行记账推荐） |
| `scripts/m6_progress_report.py` | M6 前向模拟半自动进度汇报（2026-09-15 口径加固，只读本地文件 0 写库）：仅纳入 20260817 起 `preview=0` 且符合冻结 v2 `main_l1_f4` 的正式范围，读 `m6/daily_log.csv`/`m6/trades.csv`/`m6/signals/T_*.csv` 聚合回放交易日、信号数、成交与退出、收益指标、e1–e6/g6 和观察标记；预览历史见 `m6/preview_trades_history.csv` |
| `tests/test_m6_progress_report.py` | 已通过；5 项离线测试（正式起始日/预览/非 v2 过滤、计数与指标、g6 与 low_pos、缺 daily_log、空 trades） |
| `scripts/m6_daily_signal.py` | M6 每日信号工具（2026-08-15，只读；2026-08-16 增位置观察列）：T 收盘 → 次日信号清单；不复用冻结哈希绑定构建器，从生产库表复刻冻结语义（事件层 `limit_event_normalized_v1_source.sql` + 冻结 normalize_record；概念层 raw_kpl_concept_cons × raw_kpl_list + 冻结 kpl_concept_research；行情层 daily_price/stock_basic/index_daily）；输出 `m6/signals/T_YYYYMMDD.csv`（excluded/theme_leader/overheat/market_state_up/is_signal/up_limit/one_word_t_open + 位置观察列 price_pct_60/gain_5d/low_pos_weak + row_hash；full 契约 2026-08-16 起）与 m6/daily_log.csv 信号侧行；数据库写入 0；`load_position_features` 按候选股取 T-1 前 60 日窗口（前复权）算分位/涨幅，仅观察不参与判定 |
| `scripts/strategy_terms.py` | 三线判定线术语口径单一事实来源（2026-08-23，纯常量 0 连库）：`FACTOR_DEFINITIONS` + `glossary_lines()` + `M6_GLOSSARY`/`A1_GLOSSARY`/`BC1_GLOSSARY`，供 M6/A线/BC1 三份每日报告（Excel sheet 与 markdown 速览卡）引用同一份因子定义；口径与实现逐字段对应（首封早=ll_first_time≤111039.0、封单强=ll_fd_amount/ll_amount≥当日 eligible 中位、题材扩散≥3=u_member_count≥3、题材领涨=当日 u_market_share 最大题材内 concept_u_rank==1、L1=board_streak=1、BC1=theme_lead_share_delta≥0.0161 × lg_imb≤0） |
| `tests/test_strategy_terms.py` | 已通过；5 项离线测试：术语表非空唯一、BC1⊇A1、M6⊆A1、字段引用齐全、未知键报错 |
| `scripts/run_m6_daily.py` | M6 每日编排（2026-08-16，只读）：run_daily 之后一键产出明日策略 + 9:25 预案——数据新鲜度自检（四源 + daily_price/index_daily 有 T 日数据，缺则停）→ 信号清单 + trades 预登记（T 信号行 exit_date=T+1）→ 复盘 Excel 追加 `🎯明日策略`/`⏰9：25预案` 另存新文件（不覆盖原复盘）→ `m6/plans/next_day_<T+1>.md` 速览卡（T+1 来源：库/Tushare 日历/周历回退）；数据库写入 0 |
| `scripts/verify_run_m6_daily.py` | run_m6_daily 独立验收器（2026-08-16，只读）：库重算信号与 Excel/速览卡/trades/daily_log 逐项核对、原复盘未被覆盖、read-only 声明 |
| `scripts/run_m6_daily_flow.py` | M6 每日一键流程（2026-08-16，纯编排）：复盘 Excel → run_m6_daily → 独立验收一条命令；`--with-run-daily` 自动先跑 run_daily（生产正式入口，需显式 --date），`--skip-verify` 跳过验收 |
| `tests/test_run_m6_daily.py` | 已通过；9 项离线测试：周历回退、策略/预案行构建、Excel 追加（含幂等与原文件不覆盖）、速览卡（信号日/空仓日）、信号 CSV 聚合 |
| `tests/test_run_m6_daily_flow.py` | 已通过；4 项离线测试：build_flow_plan 步骤组合（默认 / --with-run-daily / --skip-verify / 组合）与参数透传 |
| `docs/M6_RUN_DAILY_RUNBOOK.md` | M6 每日编排运行手册（2026-08-16）：一键命令、数据新鲜度自检（缺则停）、T+1 9:25 人工步骤、Excel 融合说明（追加不覆盖、sheet 全角冒号）、速览卡、边界声明 |
| `scripts/s2_6_daily_signal.py` | S2-6 A 线每日信号工具（2026-08-16，只读 0 写库）：复用 m6_daily_signal 冻结语义复刻，选择层换 A 线——a1=封单强(当日 eligible 中位)×题材扩散≥3×首封早(≤111039.0) 全环境判定；a2/a3/a4/b1 并行记账（题材领涨/情绪热/大盘up/弱市对照）；情绪 冷≤11/热≥20（冻结锚点）；可成交=eligible∧线∧非一字板；退出 T+1 开盘卖（封口）；输出 s26/signals/T_YYYYMMDD.csv（fmt 规范化单元格==哈希 token）+ s26/daily_log.csv；首跑 20260814：a1=1/信号 1，独立验收全过 |
| `scripts/verify_s2_6_daily_signal.py` | S2-6 独立验收器（2026-08-16，只读）：契约/行哈希/业务键、数据库重算（数值列 float + fmt 归一比对）、信号语义（a1 判定线=合格&封单强&扩散≥3&首封早&非一字板） |
| `scripts/run_s2_6_daily.py` | S2-6 每日编排（2026-08-16，只读；2026-08-17 增 V1(2%) 条件退出并行记账）：run_daily + s2_6_daily_signal 之后一键产出 A 线明日策略 + 9:25 预案——数据新鲜度自检（复用 M6 口径，缺则停）→ 读 s26/signals/T_<T>.csv（a1 判定线）→ 复盘 Excel 追加 `🎯明日策略·A线速翻倍`/`⏰9：25预案·A线速翻倍` 两 sheet 另存 `复盘_<T>_专业版_明日策略_A线.xlsx`（不覆盖原复盘与 M6 产物）→ s26/plans/next_day_<T+1>.md 速览卡；sheet 顶部【策略差异对照】明确 M6 v2 vs S2-6 A线差异（含 V1(2%) 条件退出标注）；并行记账 a2/a3/a4/b1 逐日记录；9:25 预案新增条件退出分支（开盘≥挂单价×1.02 → cond_hold=1） |
| `scripts/s26_common.py` | S2-6 A 线共享纯函数（2026-08-16；2026-08-17 增 cond_hold_flag）：信号 CSV 装载（fmt 规范化单元格 bool/数值）、a1 可成交掩码、并行记账计数、V1(2%) 条件退出触发标记（T+1 开盘≥up_limit×1.02）；run_s2_6_daily 与 fill_s2_6_trades 共用，消除循环导入 |
| `scripts/fill_s2_6_trades.py` | S2-6 trades 预填/回填工具（2026-08-16，只读 0 写库；2026-08-17 增 V1(2%) 条件退出列）：读 s26/signals/T_*.csv（a1 判定线）→ 从库预填/回填 s26/trades.csv——auction_price=raw_stk_auction(T+1)、exit_date/open_price/exit_price=daily_price(T+1) 开盘（T+1 开盘卖封口基准）、gross/net=open(T+1)/up_limit(T)−1（net 扣 20bp）；cond_hold/cond_exit_date/cond_exit_price/cond_*_return（触发=持有至 T+2 开盘卖，T+2 收盘后回填；未触发≡基准）；filled 默认=竞价≤挂单价且非一字板，人工列 filled/fill_reason/notes 仅填空保留；同步回填 s26/daily_log.csv fillable/filled/exited |
| `scripts/merge_strategy_excels.py` | 三线明日策略 Excel 合并（2026-08-16 双线；2026-08-17 扩三线，纯文件 0 连库）：把 M6（`复盘_<T>_专业版_明日策略.xlsx`）+ A线（`..._A线.xlsx`）+ BC1（`..._BC1.xlsx`）合并为 `复盘_<T>_专业版_明日策略_三线.xlsx`——总览 → M6 两 sheet → A线 两 sheet → BC1 两 sheet → 其余复盘 sheet；每 sheet A3 加策略线标注；单线文件与原复盘不覆盖；幂等 |
| `scripts/run_strategy_daily_flow.py` | 三线每日一键流程（2026-08-16 双线；2026-08-17 扩三线，只读编排）：run_m6_daily → M6 验收 → s2_6_daily_signal → A线 验收 → run_s2_6_daily → s2_7_daily_signal → BC1 验收 → run_s2_7_daily → 合并三线 Excel；`--with-run-daily`/`--skip-verify` 可选；run_daily.py 末尾已挂入该环节（allow_fail） |
| `tests/test_merge_strategy_excels.py` | 已通过；6 项离线测试：sheet 顺序与三线标注、幂等重跑、单线源文件不被改动、缺 A线/BC1 文件报错 |
| `tests/test_run_strategy_daily_flow.py` | 已通过；5 项离线测试：build_flow_plan 步骤组合（默认 / --with-run-daily / --skip-verify）与 verify_a1/verify_bc1 CSV 路径透传 |
| `scripts/crossval_kpl_substitute.py` | kpl_list 缺席替代口径对拍验证（2026-08-19，只读 0 写库）：历史窗口内同日双口径各跑一遍事件层→候选池→七线信号（a1/a2/a3/a4/b1/bc1/m6），输出行级决策字段一致率、信号级一致率（逐日逐股可成交口径）与差异分类（streak/source_gap/conflict/row_missing/concept 等）；替代口径语义=事件分类取 limit_list_d.limit、连板数取 daily_price.limit_times→ll_limit_times→ll_up_stat(N==M)（忠实冻结）、N天M板 排除（默认近 13 日次数>连板；`--ntm-gap-max N` 组合规则：次数>连板 且 last_gap≤N；`--ntm-protect-streak` 真连板>=2 跳过排除）、kpl 缺席视为设计内（source_gap 降级）、概念层事件事实由 limit_list_d 重建（`--concept-has-u-dp` 以日线 is_limit 全市场补齐 has_u）；kpl 缺席日自动切换为替代口径演示（产出 T 晚信号清单）；门禁=信号级一致率≥95%（--min-signal-consistency）；2026-08-19 已拍板方案 A：v3 对拍达标判定后，替代口径落地为每日预览预案（见 `kpl_substitute_preview.py`），不再以门禁拦截当晚出预案；`--theme-sub` 模式（2026-08-19）：对拍对象改为题材重建 vs 完整口径（sub 侧仅概念层用 kpl_list.theme 重建，候选级逐行对比，不含 bc1），用于扩窗前主题因子重建的候选级闸门；**跑批结论=候选级行一致率 42.58%、m6/a2 信号一致率 10.89%/8.88%，主题重建不可行**（§10.3）；输出 reports/crossval_kpl_substitute_<start>_<end>_<ts>.json + _diffs.csv |
| `scripts/diag_concept_hasu_sources.py` | 概念层 has_u 来源单日对拍（2026-08-19，只读 0 写库）：orig（kpl tags）vs sub（ll U + dp is_limit 补齐）的 has_u 对称差分行明细（kpl tag/ll limit/dp is_limit/dp limit_times/last_gap/trailing）+ 两口径概念层 u_member_count/u_market_share 差异（定位 theme_leader/top3 翻转，即 m6 假信号根源）；参数 --date/--ntm-gap-max/--ntm-protect-streak |
| `scripts/diag_kpl_streak_sources.py` | kpl status vs 替代连板来源秒级诊断（2026-08-19，只读 0 写库）：对 U 事件逐行比对 board_streak_from_event(kpl status) 与三个候选替代来源——ll_limit_times / ll_up_stat(N==M) / daily_price.limit_times——的一致率与分歧示例；忠实替代连板数（含 None==None 全口径一致率与漏排 n=）；N天M板 规则搜索（现 13 日次数规则 vs gap≤N 排除的一致率/过度排除/漏排/最优 N）；has_u 三源覆盖（kpl/ll/dp is_limit 差集，判断概念层能否用日线重建）；orig 解析 None 的行（kpl_statuses 分布） |
| `scripts/kpl_substitute_preview.py` | kpl_list 缺席替代口径预览装配（2026-08-19，方案 A，只读 0 写库）：`kpl_day_row_count` / `preview_required`（kpl 缺席且 limit_list_d 在场才走预览）/ `substitute_day_artifacts`（单日替代口径完整装配：事件层由 limit_list_d 重建 + 日线 is_limit 全市场补齐 has_u + v3 run-window NTM 规则，与 crossval 对拍逐字同源，输出 M6 基础帧 + 概念/事件事实 + 派生上下文，供 m6/s2_6/s2_7 生成器与验收器复用）；`ensure_preview_column` / `preview_note` 纯函数；预览=信号 CSV `preview=1`、编排不预登记 trades、9:25 完整口径重跑覆盖为正式（预览≠下单依据） |
| `tests/test_kpl_substitute_preview.py` | 已通过；12 项离线测试：预览纯函数（preview_note 文案 / ensure_preview_column 补列）、三线信号契约含 preview 列（m6/s2-6/s2-7 的 SIGNAL_COLUMNS 与 BOOL_COLUMNS）、行哈希把 preview 纳入（预览与正式哈希可区分）、验收器对无 preview 历史产物兼容（check_schema 自动补 0）、替代口径端到端纯链路（注入替代连板数→source_gap 降级→board_streak 可解析） |
| `tests/test_crossval_kpl_substitute.py` | 已通过；23 项离线测试：替代连板数（ll_limit_times 优先/ll_up_stat 回退/非法）、N天M板 排除（13 日次数规则 + gap 规则 `--ntm-gap-max`）、kpl 列剥离、替代事件源构建（丢 kpl-only 行/注入连板数）、kpl 缺席语义覆盖（source_gap 降级）、概念层替代事件事实（含日线 is_limit 补齐 has_u）、行差异分类、端到端“3天2板 边缘→替代口径入池→信号级差异” |
| `tests/test_crossval_theme_substitute.py` | 已通过；5 项离线测试：theme_concept_frame 重建概念层（仅 tag=涨停、theme 多值拆分/去重、hot_num=0、空帧/缺列容错）与重建后 concept_day_metrics 语义（u_member_count/u_market_share 与策略同源） |
| `tests/test_fill_s2_6_trades.py` | 已通过；17 项离线测试：prefill 全部分支（一字板/竞价≤挂单价/竞价缺失/无 T+1/无涨停价/开盘高于挂单价）、gross-net 公式、V1(2%) 条件退出（触发+T+2 回填/触发但 T+2 缺失/未触发≡基准/边界含等号/缺失留空）、merge 保留人工列、load_all_a1_signals 聚合、daily_log 回填 |
| `tests/test_run_s2_6_daily.py` | 已通过；10 项离线测试：信号 CSV 装载（fmt 单元格 bool/数值）、a1 可成交掩码、并行记账计数、策略/预案行构建、Excel 追加（幂等与原文件不覆盖 + 差异标注存在 + V1(2%) 条件退出文案）、速览卡（信号日/无信号日） |
| `docs/S2_6_RUN_DAILY_RUNBOOK.md` | S2-6 每日编排运行手册（2026-08-16；2026-08-19 §2.2.1 改为方案 A 预览预案）：每日操作（s2_6_daily_signal → verify → run_s2_6_daily）、数据新鲜度自检（kpl 缺席→预览降级，其余源仍缺则停）、9:25 人工步骤（完整口径覆盖复核）、Excel 融合说明、与 M6 并行关系表、边界声明 |
| `docs/S2_6_FORWARD_DESIGN.md` | S2-6 A 线前向模拟设计（2026-08-16）：A 线语义冻结（首封早/扩散/封单强/情绪档）、a1–b1 线定义与角色、工具与记录、前向判据（≥40 交易日/≥30 笔可成交/9:25 人工记录）、20260814 首跑与哈希修复记录、§8 每日编排（run_s2_6_daily + 策略差异标注） |
| `scripts/regime_split_precheck.py` | regime 分层只读预检（2026-08-19，0 写库）：复用 S2-5 的 `_stats`/`gates`/`max_drawdown` 与 `s2_exit_precheck.simulate_rows`；4 套 regime 定义（生产 `mom20_pct` / S2-5 `mom20_close` / `ma60` / `breadth_z20`）分 up/range/down；输出各 regime 天数占比、A1–A4/B1/CTL 分段 e1–e6 表与 down 段聚焦；可选 JSON 本地输出（0600） |
| `tests/test_regime_split_precheck.py` | 已通过；14 项离线测试：close ratio / MA60 / breadth / 生产 market_state / 线谓词 / 分段门禁（一字板排除、样本不足） |
| `docs/REGIME_SPLIT_PRECHECK.md` | Regime 分层预检设计+证据（2026-08-19 跑批完成）：四套 regime 定义天数、A1–A4/B1/CTL 分段 e1–e6、down 段聚焦；结论=down 非 A1/B1 死亡区、CTL 无封单×扩散在 down 不过 e4、ma60 down 段仅 34 日不足 e6、制度开关/仓位层暂不落地 |
| `docs/TREND_MAIN_WAVE_KICKOFF.md` | 趋势/主升浪策略研究交接（2026-08-20，新对话开场继承用）：研究目标与定位（紫金式=商品周期驱动+业绩+板块共振，与打板线正交）、继承的策略线资产（M6 v2 冻结/A方案落地/B证伪/小扩窗证伪→C）、数据起点表（趋势线不受题材硬墙限制，可用 1990+ 长历史含真熊验证）、仓库开发规范铁律、四步研究路线（标注器→PRECHECK→回测→并行记账）、待拍板口径（候选池/买入/离场/成本）与新对话开场词 |
| `docs/TREND_MAIN_WAVE_ANNOTATOR_DESIGN.md` | 主升浪标注器研究设计（2026-08-20 已拍板并落地；2026-08-22 修正复权红线）：只读 0 写库；复权 `adj_close=close×adj_factor`；`prior high` 用 `adj_close.ffill()` 防孤立缺失污染 250 日窗口；事件主口径 W1=250 日新高锚+60 日内 +40%/期间回撤 ≤15%/最短 10 日，−15% 峰值回撤离场+250 日时间止损；敏感性 S1（120日/40日/+30%）、S2（W1+20日内+15%）；候选池=全 A 标注 + amount_ma20 流动性分层（回测池暂定 ≥2亿）；买入次日开盘、成本单边 15bp（暂定）；输出 wave_events/breakout_attempts/summary/manifest |
| `scripts/trend_main_wave_annotator.py` | 主升浪标注器（2026-08-20，只读 0 写库；2026-08-22 修复 2021–2023 复权窗口污染）：按 ts_code 流式读 `daily_price`，全 A 后视标注 W1/S1/S2（`--variant w1|s1|s2|all`），`adj_close=close×adj_factor` + 上市日过滤 + `prior high` 用 ffill 序列（前向确认窗口仍严格有效）+ 非重叠波段 + 离场段 adj 缺失截断；默认输出按窗口隔离 `reports/trend_main_wave_annotator/<data_start>_<analysis_start>_<end>/` 的 `wave_events.csv.gz`/`breakout_attempts.csv.gz`/`summary.json`/`manifest.json`（0600），summary 含逐年分布/流动性分层/大盘状态/紫金样例 |
| `tests/test_trend_main_wave_annotator.py` | 已通过；11 项离线测试：W1 确认与非重叠抑制、假突破、峰值前回撤过滤、S2 快速启动、lookback 内孤立缺失不扼杀锚点、market_state 阈值、prepare_stock_frame、hash_series 确定性、build_summary 空/单波、离场段 adj 缺失截断 |
| `docs/TREND_MAIN_WAVE_ANNOTATOR_EVIDENCE.md` | 主升浪标注器首轮跑批证据（2026-08-20，只读 0 写库；2026-08-22 修复并重跑）：W1 全窗口 7017 波形态分布、真启动 base rate 2.12%、S1/S2 对照、紫金 5 段样例；2021–2023 波 1/10/1、锚点 63/463/12 已定位为 `20210330`/`20220809`/`20230201` 三个全市场单日 `adj_factor` NULL 污染 250 日窗口（非 close 大面积 0/空），修复后恢复 424/70/218 波，含只读诊断 SQL |
| `docs/TREND_MAIN_WAVE_PRECHECK_DESIGN.md` | 趋势/主升浪 PRECHECK 研究设计（2026-08-23 已拍板并落地）：真启动=W1 波段 t0，假突破=非重叠未确认锚点，波内排除；主口径候选池 P1=`amount_ma20_yi≥2亿`，敏感性 P2≥5亿/P3<2亿/P0 全 A；特征=ret20/60/120/250、MA 乖离与多头排列、prior_base_days、amount_ratio、daily_basic 换手/量比/流通市值、行业 ret20/60 中位数与相对强弱；四分位分档 true_rate lift + fwd_ret(20/40/60/120)，不引入 ML、不定 e1–e6 收益门禁 |
| `scripts/trend_main_wave_precheck.py` | 趋势/主升浪 PRECHECK（2026-08-23，只读 0 写库）：读标注器 `wave_events.csv.gz`/`breakout_attempts.csv.gz` 打 true/false/interior 标签，流式读 `daily_price` 算启动日特征，`tdx_industries`×`daily_price` 算行业 ret20/60 中位数，`daily_basic` 按 (ts_code,trade_date) 精确批量读换手/量比/流通市值；输出 `reports/trend_main_wave_precheck/<窗口>/` 的 `feature_bucket.csv.gz`/`summary.json`/`manifest.json`（0600） |
| `tests/test_trend_main_wave_precheck.py` | 已通过；6 项离线测试：true/false/interior 标签、候选池分层、合成序列启动日特征、四分位分档 true_rate/lift、summary 空/双样本 |
| `docs/TREND_MAIN_WAVE_PRECHECK_EVIDENCE.md` | 趋势/主升浪 PRECHECK 跑批证据（2026-08-23，只读 0 写库）：true=7017/false=197316/interior=127215；池 base rate P1 2.42%/P2 2.11%/P3 4.03%/P0 3.43%；最强特征 prior_base_days 长平台与 volume_ratio 突破放量，低动量/少 MA 多头/相对行业低位更易真启动；P1 门禁（pbd≥9 × vr≥1.70 × spread≤0.068 × up）true_rate 9.97%、lift 4.13× 且 payoff 不衰减；下一步=步骤 3 回测设计 |
| `docs/TREND_MAIN_WAVE_BACKTEST_DESIGN.md` | 趋势/主升浪 最简信号+回测研究设计（2026-08-23 已拍板并落地）：信号=冻结阈值 P1 门禁；T+1 开盘买、一字板/停牌/复权缺失不可买；trail15 主离场（−15% running peak+250 日时间止损），敏感性 trail10/20/atr20/ma60/label_exit；成本单边 15bp（敏感性 10/20bp）；组合=每笔等额资金逐日 mark-to-market 等权（不设并发上限）；walk-forward 扩窗年度步进 2015+ OOS；门禁 e1–e6 + 中位持有≥15 日 |
| `scripts/trend_main_wave_backtest.py` | 趋势/主升浪 最简信号+回测（2026-08-23，只读 0 写库）：读 PRECHECK `feature_bucket.csv.gz` 按冻结阈值过滤信号，服务端游标流式读 `daily_price` 逐股撮合（避免整表缓冲），T+1 开盘买、一字板不可买、trailing/ATR/MA60/label 离场、一字跌停顺延上限 5 日、对称复权缺失跳过；输出 `reports/trend_main_wave_backtest/<窗口>/` 的 `trades.csv.gz`/`equity_daily.csv.gz`/`summary.json`/`manifest.json`（0600） |
| `tests/test_trend_main_wave_backtest.py` | 已通过；18 项离线测试：冻结阈值过滤、label "false" 字符串解析、T+1 买入/一字板/复权缺失跳过、trailing 离场/时间止损、跌停顺延、成本统计、逐日净值与回撤、门禁 e1–e6、walk-forward P1 过滤、跨批次流式分组 |
| `docs/TREND_MAIN_WAVE_BACKTEST_EVIDENCE.md` | 趋势/主升浪 回测跑批证据（2026-08-23，只读 0 写库）：P1:trail15 n=1866 mean +1.83%/PF 1.232/盈亏比 2.394，过 e1/e2/e3/e5/e6 但 e4 组合回撤 −99.5% 惨败；根因=无持有期 regime 离场，熊市反弹反复开仓；label_exit 最优但仍 −86%；下一步=加 regime 离场后重跑 |
| `docs/TREND_MAIN_WAVE_BACKTEST_V2_DESIGN.md` | 趋势/主升浪 回测 v2 研究设计（2026-08-23 已拍板并落地）：D-v2-1..5——A=持有期 regime 离场（ma60 六阶段 down / state 20 日动量 down），B=并发上限 cap∈[10,20] + 固定总资金每笔等权 1/cap（满仓跳过），离场 trail15/trail20/label_exit，成本 15bp，复用 v1 冻结阈值信号，门禁 e1–e6 + 中位持有≥15 日 |
| `scripts/trend_main_wave_backtest_v2.py` | 趋势/主升浪 回测 v2（2026-08-23，只读 0 写库）：复用 v1 信号过滤/逐股撮合/统计，新增持有期 regime 离场（ma60/state）与并发上限+固定资金组合口径；服务端游标流式读 `daily_price`（3.7GB WSL 防 OOM）；输出 `reports/trend_main_wave_backtest_v2/<窗口>/` 的 `trades.csv.gz`/`equity_daily.csv.gz`/`summary.json`/`manifest.json`（0600） |
| `tests/test_trend_main_wave_backtest_v2.py` | 已通过；8 项离线测试：regime 离场过滤、并发上限满仓跳过/固定资金组合、A+B 统计、回撤、门禁 e1–e6 |
| `docs/TREND_MAIN_WAVE_BACKTEST_V2_EVIDENCE.md` | 趋势/主升浪 回测 v2 跑批证据（2026-08-23，只读 0 写库）：regime down 日 ma60=2007/state=1897；主口径 P1:trail15:ma60@10 成交 464、mean +1.17%/PF 1.171/max_dd −71.4%（峰值 2015-06-03→谷值 2025-06-20 十年水下）；全表 e4 均不过（最接近 P3 −34.8%/P0 −37.0%）；A+B 把回撤从 −99.5% 收到 −35%~−71% 但纯价格/量能/行业共振技术分支仍不可交易；下一步 A=回补基本面/商品周期、B=更快 regime 离场、C=封存技术分支 |
| `scripts/backfill_fina_history_dry_run.py` | 趋势/主升浪线 基本面历史补数（2026-08-23，默认 dry-run 0 写库）：按 tushare `fina_indicator`（必填 ts_code）分批回补 2017Q1 起历史报告期；按上市日过滤、逐批校验、(ts_code,end_date) 保留最新 ann_date，反射表类型 `INSERT ... ON CONFLICT DO NOTHING` 幂等只补缺 |
| `tests/test_backfill_fina_history.py` | 已通过；24 项离线测试：报告期生成、缺失期判定、代码分批、上市日过滤、单批校验、ann_date 去重（含 NaN 语义）、库表列对齐 NaN→None、参数校验 |
| `scripts/backfill_fut_daily_dry_run.py` | 趋势/主升浪线 商品期货补数（2026-08-23，默认 dry-run 0 写库）：按年分块拉 tushare `fut_daily` 沪金 AU.SHF/沪铜 CU.SHF 主力连续（2010+），逐块校验/三分类重叠，`ON CONFLICT DO NOTHING` 幂等 |
| `tests/test_backfill_fut_daily.py` | 已通过；11 项离线测试：单块校验（缺字段/错代码/坏日期/区间外/重复键/空块）、参数校验 |
| `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_DESIGN.md` | 趋势/主升浪 基本面+商品周期共振 PRECHECK 研究设计（2026-08-23 已拍板并落地）：在技术锚点上叠加业绩（fina_indicator 点对点）与商品周期（fut_daily 沪金/沪铜）共振；D1 业绩时点=merge_asof 后向、D2 商品时点=merge_asof 后向、D3 资源行业静态集合、D4 窗口 2019+、D5 P1 主/P0/P2/P3 敏感分档 true_rate lift、D6 输出 feature_bucket_fund.csv.gz/summary.json/manifest.json |
| `scripts/trend_main_wave_fundamental_precheck.py` | 趋势/主升浪 共振 PRECHECK（2026-08-23，只读 0 写库）：读 PRECHECK feature_bucket.csv.gz，fina_indicator 点对点（ann_date≤t0 最近一期）+ fut_daily AU/CU 动量/MA60 共振 + 资源行业旗标，分档 true_rate lift + fwd_ret60；输出 reports/trend_main_wave_fundamental_precheck/<窗口>/（0600） |
| `tests/test_trend_main_wave_fundamental_precheck.py` | 已通过；15 项离线测试：资源行业判定、财报新鲜度、fina 点对点右表、fut 宽表、merge_asof 后向（dtype/全局单调）、旗标派生、flag 分表、summary |
| `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_EVIDENCE.md` | 趋势/主升浪 共振 PRECHECK 跑批证据（2026-08-23，只读 0 写库）：min_t0=20190101 锚点 98669；`commodity_up` 各池 lift 0.95–0.99×（黄金高动量档反而最低）、`resource_commodity_up` 弱于静态 `is_resource`（1.16–1.49×）、业绩顶档仅 ~1.2× 且全锚点 fwd_ret_60 中位仍负 → 按设计 §5 封存基本面/商品周期共振分支，不进入回测；静态资源行业留档为弱先验 |
| `docs/TREND_MAIN_WAVE_BACKTEST_V3_DESIGN.md` | 趋势/主升浪 回测 v3 研究设计（2026-08-23 已拍板并落地）：在 v2 上只把指数 regime 离场换成更快——主口径 ma20（close<MA20），敏感 ma10/ma20s（MA20 斜率确认）/state10（10日动量≤−2%），ma60 基线；离场 trail15 主/trail20/label_exit；池 P1 主/P0/P3；并发 10 主/20 敏感；down 当日收盘清仓+不开新仓；硬停=全表 e4 不过 −30% 则封存整线 |
| `scripts/trend_main_wave_backtest_v3.py` | 趋势/主升浪 回测 v3（2026-08-23，只读 0 写库）：复用 v2 的 apply_regime_exit/trade_daily_map/simulate_portfolio，新增 build_regime_off_v3 产出 5 个 regime 的 down 日集合（ma60/ma20/ma10/ma20s/state10）；输出 reports/trend_main_wave_backtest_v3/<窗口>/（0600） |
| `tests/test_trend_main_wave_backtest_v3.py` | 已通过；10 项离线测试：ma20/ma10 down、ma20s 斜率确认、state10 阈值边界、ma60 基线、空表/预热期 NaN、常量口径 |
| `docs/TREND_MAIN_WAVE_BACKTEST_V3_EVIDENCE.md` | 趋势/主升浪 回测 v3 跑批证据（2026-08-23，只读 0 写库）：主口径 P1:trail15:ma20@10 max_dd −62.5%，P1 无一线 e4 过 −30%（最好 −40.5%）；唯一 e4 过的 P0/P3:trail15:ma10 中位持有 5–6 日、PF 1.30/1.42、近三年 mean 近零（退化快翻转）→ 触发设计 §8 硬停，封存整条趋势/主升浪线 |
| `docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_DESIGN.md` | 趋势/主升浪 超级周期择时 PRECHECK 研究设计（2026-08-23 已拍板并落地）：把入场门从「250 日新高突破常开」改为「超级周期先行、突破后行、平时空仓」；S1 主=指数 close>MA200 且 MA50>MA200，S2/S3 敏感，S0 参照；窗口=连续满足且 ≥60 交易日；判据=覆盖 ≥50% 真启动 × inside lift≥1.2× × 无 lookahead |
| `scripts/trend_main_wave_supercycle_precheck.py` | 趋势/主升浪 超级周期择时 PRECHECK（2026-08-23，只读 0 写库）：读 feature_bucket.csv.gz + 指数 000001.SH 长周期 regime（S1/S2/S3/S0），按 inside/outside 分桶 true_rate lift + fwd_ret_60 + 覆盖度 + 逐年分布；输出 reports/trend_main_wave_supercycle_precheck/<窗口>/（0600） |
| `tests/test_trend_main_wave_supercycle_precheck.py` | 已通过；12 项离线测试：连续窗口收段、S1/S2/S3/S0 超级周期窗口、t0 窗口命中向量、非法 regime、常量 |
| `docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_EVIDENCE.md` | 趋势/主升浪 超级周期择时 PRECHECK 跑批证据（2026-08-23，只读 0 写库）：S1 覆盖 71.1% 真启动但 P1 主口径 lift 仅 1.198×、fwd60 仍 −8.6% 且 2016/2017/2018/2019/2020/2024 六年反向；S0 lift 2.43×/fwd60 转正但覆盖仅 12.3% → 按设计 §5 不过，封存超级周期择时路线，趋势线维持整线封存 |
| `scripts/regime_forward_tracker.py` | 前向 regime 分桶样本追踪（2026-08-19，只读本地 0 连库）：读 m6/s26/s27 的 daily_log/trades，按 market_state 累计 up/range/down 日数、交易行、filled、已退出与 realized mean/PF/盈亏比/回撤；e5/e6 进度提示；支持 `--index-history` 追加 ma60/ma250_filtered 宏观标签分桶（仅观察） |
| `tests/test_regime_forward_tracker.py` | 已通过；7 项离线测试：CSV 缺失、regime 匹配、realized 统计/回撤、filled 语义、progress 计数 |
| `scripts/regime_history_audit.py` | 上证指数长历史 regime 标定审计（2026-08-19 已跑批，只读 0 写库）：对比 mom20_pct / ma60 / ma250 / ma250_slope / ma60_ma250 五套定义的连续段、切换频率、单日段占比，并与 2014-15牛、2015-16熊、2018熊、2019-21结构牛、2021-24调整、2024-25修复对拍；结论=生产 mom20_pct 太碎不适合作熊市制度开关（2018 熊 down 仅 52%）、ma60 六阶段主导全部正确、需换定义+段长过滤（须 `--start 20100101` 保证 MA250 预热）；`--dump-tags` 导出本地标签 CSV（含 ma250_filtered 最小 10 日连续段过滤） |
| `tests/test_regime_history_audit.py` | 已通过；8 项离线测试：ma250/ma250_slope/ma60_ma250 状态、ma250_filtered 最小连续段、连续段切分、summary 计数与切换、已知阶段主导状态 |
| `scripts/window_coverage_audit.py` | 研究窗口市场特征覆盖审计（2026-08-19，只读 0 写库）：market_state(up/range/down) 天数分布与连续 up/down 最长段、sentiment 冷/中/热（冻结池 eligible 三分位，同 s2_5）、涨停家数（kpl tag=涨停 优先/limit_list_d 回退）与最高板（池内 max_board_height 列=真实市场高度）波峰-波谷周期轮数（5 日均线平滑）、千股跌停（kpl tag=跌停 优先）、月度指数收益（000001.SH）与连续负月、数据底库起点探测（扩窗到 3-5 年可行性，逐表失败 rollback 不级联）、典型市场特征清单（完整主升浪/阴跌熊市/震荡市/急牛脉冲/千股跌停/情绪冰点/情绪沸点/多轮情绪周期，代理规则标注 覆盖/部分/缺失）；与 `regime_split_precheck`（分段门禁）互补，前者回答“窗口覆盖了哪些特征/能否扩窗”，后者回答“各 regime 段内是否过 e1–e6” |
| `tests/test_window_coverage_audit.py` | 已通过；20 项离线测试：tercile/sentiment 分档、波峰-波谷周期计数（含退化输入）、月度收益与连续负月、月度范围过滤、连续段计数、特征清单代理判定边界（覆盖/部分/缺失） |
| `scripts/probe_kpl_theme_rebuild.py` | kpl_list.theme 题材重建可行性探测（2026-08-19，只读 0 写库）：theme 按年填充率（2018+ ≥98.8%）、重叠窗口 20241014..20260728 逐日对比 theme 重建 vs `raw_kpl_concept_cons` 的当日最大题材涨停成员数与扩散≥3 旗标（一致率 98.9%，判定可行）；SQL join（`cons.con_code=kpl.ts_code`）优先、pandas 兜底+格式诊断（共日数/代码单独匹配/格式占比/样例） |
| `tests/test_probe_kpl_theme_rebuild.py` | 已通过；7 项离线测试：theme 多分隔符拆分/去重/空值、按日 top_count 与扩散≥3、一致性率计算与空窗口 |
| `scripts/backfill_index_daily_dry_run.py` | 000001.SH `index_daily` 长历史补数（2026-08-19，默认 dry-run 0 写库）：按年分块拉取 tushare `index_daily`、逐块校验（字段/代码/日期/去重）、与库内已有行做三分类重叠分析（新补/已存在/库有源缺）与 close/pct_chg 一致性抽查；`--apply` 以 `ON CONFLICT DO NOTHING` 只补缺不覆盖，幂等可重跑 |
| `tests/test_backfill_index_daily.py` | 已通过；17 项离线测试：按年分块边界、单块校验（缺字段/错代码/坏日期/区间外/重复键/空块）、重叠三分类、close/pct_chg 一致性（含 NaN 语义） |
| `scripts/fill_m6_trades.py --auction-missing-assume-filled` | 小扩窗评估重放模式（2026-08-19 已跑批，只读 0 写库，仅 `--window`）：`raw_stk_auction` 20250116 前 T+1 竞价缺失期按交易所价格上限规则（竞价≤涨停价）默认成交（T 非一字板按 `up_limit` 挂单必然成交，与现有 filled 语义一致；`auction_price` 留空，net 公式不变）；audit.json 记 `auction_missing_fill`/`auction_missing_fills`；跑批结论=扩窗段 67 日仅 3 信号（up 32 日设计性空仓）、全窗 vs 基线仅 +3 笔 → 小扩窗不转正，维持方案 C（详见 `docs/REGIME_SPLIT_PRECHECK.md` §12.1） |
| `scripts/portfolio_allocation.py` | A 仓位层模拟（2026-08-17，离线 0 连库）：固定双槽/半 Kelly/波动率目标/回撤降杠杆对比；结论=固定双槽与回撤降杠杆 Calmar 最高，半 Kelly/波动率目标降回撤但收益降更多；绝对 final 仅相对排序（A 层无持仓期 mark-to-market） |
| `tests/test_portfolio_allocation.py` | 已通过；11 项离线测试：Kelly/波动率/回撤仓位分档、双槽跳过第三笔、交易日并集、正收益单槽模拟 |
| `scripts/theme_lifecycle_features.py` | B 题材生命周期特征构建（2026-08-17，离线读冻结 CSV）：lead 题材 age/hot_num_mom/share_delta/ratio_delta/加速度概念数；输出 `/tmp/theme_lifecycle_features_20260817.csv.gz` |
| `tests/test_theme_lifecycle_features.py` | 已通过；5 项离线测试：前交易日、concept_metrics、candidate_features lead/聚合、无题材返回 None |
| `scripts/theme_lifecycle_diag.py` | B 特征诊断（2026-08-17，离线）：A1 门禁分位方向、相关性、小样本提示 |
| `tests/test_theme_lifecycle_diag.py` | 已通过；2 项离线测试：相关特征报告、小样本提示 |
| `scripts/fund_flow_shape_precheck.py` | C 资金流形态预检（2026-08-17，只读 0 写库）：在 board_ladder v2 上检验 net_mf_ratio/lg_imb/elg_imb/累计与加速/龙虎榜席位；结论=净流入无方向、lg_imb 低组呈反转；A1+lg_imb≤0 n=808 +2.39%/PF 8.56/回撤 −12.4% |
| `tests/test_fund_flow_shape_precheck.py` | 已通过；3 项离线测试：A1 复刻语义、flow_features 比率与不平衡、门禁统计 |
| `scripts/bc_combo_precheck.py` | B×C 组合预检 + A 仓位串接（2026-08-17，只读 0 写库）：8 条组合全过 e1–e6，推荐 A1+B_SHARE+C_LG_NEG n=467 +2.57%/PF 9.95/盈亏比 3.44/回撤 −7.0%；B 冻结阈值 age=146.0 / hot_num_mom=0.0449 / share_delta=0.0161 |
| `tests/test_bc_combo_precheck.py` | 已通过；1 项离线测试：line_masks A1 计数语义 |
| `sql/probe_capital_flow_inventory.sql` | 只读资金流盘点 SQL（2026-08-17）：stock_moneyflow 覆盖 884 交易日、top_list_detail 自 20251226 起 149 日；首板 T 日 23428 行/资金流覆盖 23135/龙虎榜 2684 |
| `scripts/s2_7_daily_signal.py` | S2-7 BC1 每日信号工具（2026-08-17，只读 0 写库）：复用 m6_daily_signal 冻结语义复刻 + `s2_6_daily_signal.add_a_line_markers`；BC1=A1×领涨题材 u_market_share 日变化≥0.0161×lg_imb≤0；`concept_share_delta_map`/`load_lg_imbalance`/`add_bc1_markers`/`apply_selection_bc1` 纯函数；输出 s27/signals/T_YYYYMMDD.csv + s27/daily_log.csv |
| `scripts/s27_common.py` | S2-7 共享纯函数（2026-08-17）：信号 CSV 装载（fmt 单元格 bool/数值）、`bc1_signal_mask`（eligible∧bc1∧非一字板） |
| `scripts/fill_s2_7_trades.py` | S2-7 trades 预填/回填（2026-08-17，只读 0 写库）：从库预填 s27/trades.csv（auction/open/exit/net，net 扣 20bp；filled 默认=竞价≤挂单价且非一字板，人工列仅填空保留）；同步回填 s27/daily_log.csv |
| `scripts/run_s2_7_daily.py` | S2-7 每日编排（2026-08-17，只读 0 写库）：run_daily + s2_7_daily_signal 之后一键产出 BC1 明日策略 + 9:25 预案——数据新鲜度自检（复用 M6 口径，缺则停）→ 读 s27/signals/T_<T>.csv（bc1 判定线）→ 复盘 Excel 追加 `🎯明日策略·题材扩散·大单洗盘线`/`⏰9：25预案·题材扩散·大单洗盘线` 另存 `复盘_<T>_专业版_明日策略_BC1.xlsx` → s27/plans/next_day_<T+1>.md 速览卡；同时重建 s27/trades.csv 并回填 daily_log |
| `scripts/verify_s2_7_daily_signal.py` | S2-7 独立验收器（2026-08-17，只读 0 写库）：契约/行哈希/业务键、BC1 语义（is_a1/is_bc1/is_signal）、数据库独立重算逐行比对（含 theme_lead_share_delta/lg_imb） |
| `tests/test_s2_7_daily_signal.py` | 已通过；8 项离线测试：bc1_mask 阈值/缺失、add_bc1_markers、apply_selection_bc1 一字板排除、concept_share_delta_map 小样本、load_lg_imbalance 公式 |
| `tests/test_fill_s2_7_trades.py` | 已通过；13 项离线测试：prefill 全部分支、gross/net 公式、BC1 特征透传、merge 保留人工列、load_all_bc1_signals 聚合、daily_log 回填（含空信号日 fillable/filled/exited 补 0） |
| `tests/test_run_s2_7_daily.py` | 已通过；5 项离线测试：策略/预案行构建、Excel 追加（幂等与原文件不覆盖）、速览卡（有信号/无信号） |
| `tests/test_verify_s2_7_daily_signal.py` | 已通过；3 项离线测试：csv_token 归一、BC1 信号语义 |
| `templates/s27_trades.csv` / `s27_daily_log.csv` / `s27_equity.csv` | S2-7 BC1 记录模板：trades（含 theme_lead_share_delta/lg_imb 两审计列）、daily_log（pool/eligible/a1/bc1/seal_med/sentiment/market_state/b_share_threshold/fillable/filled/exited）、equity（净值记录） |
| `docs/S2_7_FORWARD_DESIGN.md` | S2-7 BC1 前向模拟立项设计（2026-08-17）：BC1 判定线语义与冻结阈值、工具/记录、前向判据（≥40 交易日/≥30 笔/≥2 自然月）、离线校验、首次真实跑批（20260814 a1=1/bc1=0）、§每日编排（run_s2_7_daily + 三线合并） |
| `docs/S2_7_RUN_DAILY_RUNBOOK.md` | S2-7 BC1 每日编排运行手册（2026-08-17）：run_daily 后三线一条龙、数据新鲜度自检、9:25 人工步骤、三线 Excel 合并说明、边界声明 |
| `docs/M6_DAILY_CHECKLIST.md` | M6 每日操作清单（2026-08-16）：冻结配置、T 收盘四源/run_daily/一键编排+验收、T+1 9:25 人工分支表与记录、T+1 收盘回填、周末/节假日、10 交易日汇报节奏与判据、每日验收红线、快捷命令与记录文件一览 |
| `scripts/verify_m6_daily_signal.py` | M6 每日信号独立验收器（2026-08-15，只读；2026-08-16 双契约兼容）：契约/行哈希/业务键（full 含位置观察列；legacy 旧 CSV 按旧列集复算哈希继续可验）、信号语义（is_signal == 合格 & 领涨 & 不过热 & 非 up；low_pos_weak == price_pct_60<=1/3）、数据库重算逐行比对（full 含位置列）、冻结候选交叉核对（--frozen-candidates，窗口内生效） |
| `tests/test_m6_daily_signal.py` | 已通过；10 项离线测试：冻结真值回归（20260728 theme_leader 10/10、streak/layer 全一致、concept_day 指标逐值一致）+ 组装/过热/市场状态/一字板/行哈希单测 |
| `tests/test_verify_m6_daily_signal.py` | 已通过；9 项验收器离线测试（契约/哈希/业务键/信号语义/冻结交叉核对 + 篡改拒绝） |
| `templates/m6_trades.csv` | M6 记录表模板（人工）：signal_date/ts_code/name/layer/theme_leader/overheat/market_state_up/up_limit/auction_price/filled/fill_reason/exit_date/open_price/gross_return/net_return/notes（M6 §4） |
| `templates/m6_daily_log.csv` | M6 每日记录模板：信号侧由工具写入（pool/eligible/theme_leaders/signals/overheat_skip/market_state/max_board_height）+ 人工字段（fillable/filled/exited/notes） |
| `templates/m6_equity.csv` | M6 净值记录模板：与 dry-run 同构双槽净值/回撤日线（按真实成交价回放） |
| `docs/M6_DAILY_SIGNAL.md` | M6 每日信号工具运行手册（2026-08-15）：职责与冻结语义、每日操作、试点验收命令、记录表人工部分、数据质量与边界 |
| `docs/BOARD_LADDER_S2_TIMING_DESIGN.md` | 连板清扫 S2 打板时点预判设计（2026-08-15）：时点错配假设、主口径、两轮数据质量修复（adj_factor 单侧兜底漏洞 → 对称口径，登记 U13）、预判结果（题材领涨唯一显著正子集）；状态已更新为"预判完成 + 完整引擎已实现待跑" |
| `docs/BOARD_LADDER_SWEEP_DESIGN.md` | 连板赛道可能性清扫设计（2026-08-15）：S0–S6 探索线总表、S1 择时降级为前置过滤、S2 题材领涨诊断、待拍板登记（S-S0/S-S1/S-S2 已拍板）、未探究方案登记簿 U1–U13（只增不减，复盘时必须拿出） |
| `docs/WALK_FORWARD_V3_DESIGN.md` | walk-forward v3 设计草案（2026-08-15，S-D2 预算内最后一轮）：主口径 = v2 三层池 + v1.4 已验证过滤（过热/分散）+ 中性截断 + v1.2 执行冻结；D+2 开盘卖描述性对照；离线预判过滤后 `amount_yi` top1 母样本三层全转正（T+0 口径，待实测）；V3-A/V3-B 已拍板 |
| `docs/STRATEGY_ROADMAP.md` | 策略路线图评审版（2026-08-14）：主目标指标化（回撤上限内几何增长最大化，待拍板 S-D1）、里程碑 M1–M6（含判据/预算/退出）、H1–H4 诊断前置与前提探索预算建议（B2-D8/B2-D9/S-D2 待拍板）、已知风险与预期管理；M4 已执行（2026-08-14，无 robust 正信号，B2-D9 未触发） |
| `docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md` | 首板评分 v1.1 特征集版本设计（2026-08-11）：激活竞价分（D+1 盘前 9:29 选股）+ 概念缺失惩罚；V1.1-D6–D8 已拍板（高开硬过滤 `max_d1_gap_pct=8.0`、竞价四子分断点、`concept_missing_penalty=0.10`），工具已实现（26 项测试通过，dry-run 待执行） |
| `docs/STK_AUCTION_AVAILABILITY_BACKFILL_DESIGN.md` | D6 竞价 `available_at` 历史回填设计（2026-08-10，v1.1 数据能力版本，D6 显式修订）：`raw_stk_auction` 2,908,410 行回填 `documented`/`09:29:00+08`、发布链路（计划/备份/发布/回滚/独立验收）、研究层断言放宽与 `decision_time_policy` 更新；D6-1–D6-4 已拍板（2026-08-10，按建议全部 A） |
| `docs/STK_AUCTION_AVAILABILITY_RUNBOOK.md` | D6 回填隔离测试库演练与发布执行手册（2026-08-10）：建库/008 迁移/生产快照灌入/测试库计划与备份/dry-run/正式回填/双轨验收/回滚与恢复确认；隔离演练已收口（2026-08-11，`run_id` `58019d5c…`，§8 已固化）；生产发布已完成（2026-08-11，`run_id` `fa3d940e…`，验收 10/10 + 聚合通过） |
| `scripts/stk_auction_availability.py` | D6 回填共享模块：状态断言（发布前全表 `unknown/NULL`、发布后全表 `documented`/`09:29`）、计划/备份校验、`available_at` 规则 `(to_date+09:29:00) AT TIME ZONE Asia/Shanghai`、流式备份 CSV 渲染 |
| `scripts/prepare_stk_auction_availability_plan.py` | 只读生成 D6 回填发布计划：绑定 Git 提交与脚本 SHA-256、前置断言、行数/日期/目标值；数据库写入 0 |
| `scripts/backup_stk_auction_availability_target.py` | D6 回填发布前只读备份：受影响行业务键 + 溯源列 + `source_row_hash` 流式写 gzip CSV + manifest；数据库写入 0 |
| `scripts/publish_stk_auction_availability.py` | D6 回填发布：默认整事务回滚 dry-run，`--apply --confirm-target stock_db --confirm-rows 2908410` 才提交；同事务写运行台账（`run_mode='backfill'` + `operation=availability_quality_backfill`） |
| `scripts/rollback_stk_auction_availability.py` | D6 回填按 `run_id` 精确回滚：恢复 `unknown/NULL` 并删除本回填运行台账；默认整事务回滚，仅异常时单独授权 |
| `scripts/verify_stk_auction_availability.py` | D6 回填独立只读验收器：备份 CSV 与库表流式逐行复算业务键/`source_row_hash`/`documented`/`available_at` 规则；绑定冻结提交；数据库写入 0 |
| `sql/validate_stk_auction_availability.sql` | D6 回填独立只读验收 SQL：运行台账、行数、业务键、日期边界、0 行 `unknown` 残留、`documented` 全量、`available_at` 规则、哈希格式、`history_quality` 保持逐项 PASS/FAIL |
| `tests/test_stk_auction_availability.py` | 已通过；30 项离线测试（available_at 规则、计划/备份校验、篡改拒绝、状态断言、三重确认、脚本哈希、备份渲染） |
| `reports/first_board_scoring_dry_run_20250116_20260728_449f6263e354_20260809_185219/` | 首板评分 v1 全区间 dry-run 产物；manifest SHA-256 `108c205c...dce1f`；正式独立验收已于 2026-08-09 提交 `6b7618b` 通过（候选 19,619 + 市场摘要 369 行逐行哈希一致，数据库写入 0） |
| `reports/first_board_scoring_v1_1_dry_run_20250116_20260728_1be47a1adf37_20260811_123747/` | 首板评分 v1.1 全区间 dry-run 产物（pre_open + 竞价分 + 概念缺失惩罚）；manifest SHA-256 `7026ebce...f0`；独立验收通过（2026-08-11，冻结提交 `1be47a1`，eligible 5,970 / top2 676 / 惩罚 5,122，数据库写入 0） |
| `docs/LIMIT_EVENT_DATA_ACQUISITION_DESIGN.md` | 四源数据边界、历史起点、未来信息和分阶段授权 |
| `scripts/probe_limit_event_sources.py` | 阶段 A 已完成；只读字段、分页、单位和容量探针 |
| `reports/limit_event_source_probe_20260728.json` | 本机忽略产物；阶段 A 真实 dry-run 审计清单 |
| `docs/LIMIT_EVENT_SCHEMA_MIGRATION_RUNBOOK.md` | 阶段 B 已完成；迁移、验收、授权和回滚执行记录 |
| `sql/migrations/008_create_limit_event_raw_schema.sql` | 已正式执行；新增 4 张 raw 表和 2 张控制表 |
| `sql/validate_limit_event_schema.sql` | 已执行并通过；迁移后只读验收 |
| `scripts/backup_before_limit_event_migration.py` | 已执行并验收一次；迁移前 schema-only 备份 |
| `sql/rollback/008_drop_empty_limit_event_raw_schema.sql` | 已编写、未执行；仅允许删除全空结构 |
| `scripts/backfill_kpl_list_dry_run.py` | 阶段 C 已完成全区间 dry-run；2,078 日、578,056 行，全量哈希验收通过 |
| `docs/KPL_LIST_BACKFILL_RUNBOOK.md` | `kpl_list` 三会话执行记录、请求预算、失败规则、最终哈希和发布前门禁 |
| `docs/KPL_LIST_PUBLICATION_RUNBOOK.md` | `kpl_list` 计划、空目标备份、测试发布、独立验收、回滚和生产授权 |
| `scripts/prepare_kpl_list_publication.py` | 测试库与生产库均已执行；只读生成绑定提交的计划 |
| `scripts/backup_kpl_list_target.py` | 测试库与生产库均已执行；生产发布前空目标备份已验收 |
| `scripts/publish_kpl_list.py` | 测试库和生产库 dry-run/正式发布均通过；提交需三重确认 |
| `sql/validate_kpl_list_publication.sql` | 测试库和生产库均已执行；11 项独立只读验收通过 |
| `scripts/rollback_kpl_list_publication.py` | 测试库回滚已验证；生产未回滚，执行仍需精确授权 |
| `scripts/backfill_limit_list_d_dry_run.py` | schema v5 单日与全区间继承均已通过；提交 `30be30c` 继承 1,615 日/161,958 行，仅 1 次交易日历请求，零新增分区抓取；工具无写库入口 |
| `docs/LIMIT_LIST_D_BACKFILL_RUNBOOK.md` | `limit_list_d` 范围、质量分级、全区间证据、v4 审计否决、v4→v5 继承、请求预算和后续权限 |
| `reports/limit_list_d_backfill_dry_run_20191128_20260728_4a71dbfe6ba4/` | 本机忽略产物；schema v3 已验真 1,552 日/153,263 行，20260427 安全失败，可作为 v4 `--seed-run` 来源但不得直接续跑或发布 |
| `reports/limit_list_d_time_diagnosis_20260427_UDZ_4a71dbfe6ba4/` | 本机忽略产物；3/3 次无重试诊断，冻结 `603959.SH` 零行情占位证据 |
| `reports/limit_list_d_backfill_dry_run_20260427_20260427_cd9bb9875848/` | 本机忽略产物；schema v4 单日合规 smoke，117/117 行哈希及 0700/0600、数据库只读验收通过 |
| `reports/limit_list_d_backfill_dry_run_20191128_20260728_4a9c727e6663/` | 本机忽略产物；schema v4 全量 1,615 日/161,958 行采集与哈希验真完成，但漏标 3 条 U 类型占位，禁止发布；作为 v5 继承来源 |
| `reports/limit_list_d_backfill_dry_run_20260428_20260428_62228e673c5d/` | 本机忽略产物；schema v5 单日回归 103 行，空辅助字段占位正确标记，请求、哈希、权限和数据库只读验收通过 |
| `reports/limit_list_d_backfill_dry_run_20191128_20260728_30be30c314e5/` | 本机忽略产物；schema v5 全量 1,615 日/161,958 行，全部哈希、来源、质量、权限和数据库只读验收通过，可作为发布来源 |
| `scripts/limit_list_d_publication.py` | schema v5 发布共享验证器；绑定清单、继承、质量、目标状态、备份和脚本哈希 |
| `scripts/prepare_limit_list_d_publication.py` | 隔离库和生产库均已执行；生产只读计划绑定提交 `20a797c` 和 163,574 行 |
| `scripts/backup_limit_list_d_target.py` | 隔离库和生产库均已执行；生产空目标备份已验收 |
| `scripts/publish_limit_list_d.py` | 隔离库和生产库 dry-run/正式发布均通过；生产提交 163,574 行 |
| `sql/validate_limit_list_d_publication.sql` | 隔离库和生产库均已执行；生产 17 项独立只读验收全部通过 |
| `scripts/rollback_limit_list_d_publication.py` | 隔离测试库回滚已验证；**2026-08-16 生产首次回滚已执行**（0814 增量 run `dbc3ffb9`，93 行，detached 检出绑定提交 `224a277` 执行后切回 main） |
| `docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` | schema v5 命令、冻结值、失败门禁及 2026-08-01/02 隔离库完整执行证据；§11 生产首次回滚 + 整段重发（20260729–20260814，run `a5062328`，1,547 行，17 项验收通过） |
| `docs/LIMIT_EVENT_NORMALIZED_V1.md` | 双源规范化粒度、主源/回退、冲突、未来信息和 dry-run 契约 |
| `docs/LIMIT_EVENT_NORMALIZED_V1_DECISIONS.md` | v1 口径决策备忘：UNRESOLVED、ST 单边、事件类型分歧等决策点与选项 |
| `docs/KPL_CONCEPT_CONS_BACKFILL_DESIGN.md` | `kpl_concept_cons` 回补 dry-run 工具设计（字段、分页、门禁、验收） |
| `scripts/backfill_kpl_concept_cons_dry_run.py` | 已执行并验收：20241014–20260806 全区间 dry-run（提交 `f3f87ca`，443 日 / 4,100,070 行 / 1,633 请求 / 数据库 0 写入），生产发布待执行 |
| `scripts/verify_kpl_concept_cons_dry_run.py` | 已执行并通过（提交 `92ab201`）：逐行复算哈希、业务键、代码后缀、权限、清单勾稽与零写入门禁；manifest SHA-256 `50d3ae19...c914a` |
| `scripts/kpl_concept_cons_publication.py` | 已执行；发布共享校验：重验 dry-run、目标空状态、备份与计划绑定（隔离演练通过） |
| `scripts/prepare_kpl_concept_cons_publication.py` | 已执行；只读生成预计发布计划（绑定提交与脚本哈希） |
| `scripts/backup_kpl_concept_cons_target.py` | 已执行；只读证明发布前目标区间为空 |
| `scripts/publish_kpl_concept_cons.py` | 已执行；默认整事务回滚的受控发布，`--apply` 需精确确认 |
| `scripts/rollback_kpl_concept_cons_publication.py` | 已执行；按 `run_id` 回滚发布，默认回滚 |
| `sql/validate_kpl_concept_cons_publication.sql` | 已执行；独立只读验收运行、分区、原始行与来源契约（演练通过） |
| `docs/KPL_CONCEPT_CONS_PUBLICATION_RUNBOOK.md` | `kpl_concept_cons` 发布与回滚执行手册（隔离演练完成，生产步骤） |
| `docs/STK_AUCTION_BACKFILL_DESIGN.md` | `stk_auction` 回补 dry-run 工具设计（字段、数值口径、决策时点、门禁、验收） |
| `scripts/backfill_stk_auction_dry_run.py` | 已执行并验收：20250116–20260806 全区间 dry-run（提交 `f907774`，376 日 / 2,908,410 行 / 379 请求 / 数据库 0 写入），发布待执行 |
| `tests/test_stk_auction_backfill_dry_run.py` | 已通过；18 项离线测试（代码格式、数值口径、哈希、续跑门禁、清单勾稽） |
| `scripts/verify_stk_auction_dry_run.py` | 已执行并通过（提交 `f907774`）：逐行复算哈希、代码后缀、数值口径、权限、清单勾稽与零写入门禁；manifest SHA-256 `e2e26e3e...c412bc` |
| `tests/test_verify_stk_auction_dry_run.py` | 已通过；9 项离线测试（篡改、行哈希、口径、契约与状态门禁） |
| `scripts/stk_auction_publication.py` | 已执行；发布共享校验：重验 dry-run、目标空状态、备份与计划绑定（演练与生产发布均通过） |
| `scripts/prepare_stk_auction_publication.py` | 已执行；只读生成预计发布计划（测试库与生产库均执行，绑定提交与脚本哈希） |
| `scripts/backup_stk_auction_target.py` | 已执行；只读证明发布前目标区间为空（演练与生产均通过） |
| `scripts/publish_stk_auction.py` | 已执行；默认整事务回滚的受控发布，`--apply` 需精确确认（生产 2026-08-07 完成） |
| `scripts/rollback_stk_auction_publication.py` | 已执行；按 `run_id` 回滚发布，默认回滚（演练通过；生产未回滚） |
| `sql/validate_stk_auction_publication.sql` | 已执行；独立只读验收运行、分区、原始行与来源契约（演练与生产 12/12 通过） |
| `docs/STK_AUCTION_PUBLICATION_RUNBOOK.md` | `stk_auction` 发布与回滚执行手册（§7/§8 演练与生产记录均已固化） |
| `docs/STK_AUCTION_RESEARCH_V1.md` | `stk_auction` 竞价研究层 v1 设计：个股/全市场竞价指标、决策时点隔离、D6–D8 决策点（D6 已拍板：历史行回填 `documented`/`09:29:00+08`，研究层翻转为 `pre_open`，2026-08-11） |
| `schemas/stk_auction_research_v1.json` | v1 机器可读字段顺序、粒度与决策时点策略（D6 后 `historical_default=pre_open`、`eligible_pre_open=true`、`pit_safe_historical_claim=true`） |
| `scripts/stk_auction_research.py` | 离线可测计算模块：`gap_pct`/`amount_rank`/`gap_sign`、全市场聚合、行哈希（D6 后 `DECISION_VALUES` 默认 `pre_open`） |
| `scripts/build_stk_auction_research_dry_run.py` | 已执行；只读 dry-run 构建器；无 `--apply`、只读事务、按交易日流式输出两个 gzip CSV + summary/audit/manifest（2026-08-08 提交 `06f202f` 全区间 v1 基线完成；D6 后断言放宽为全表 `documented`，2026-08-11 提交 `0711cb4` pre_open 重跑完成） |
| `scripts/verify_stk_auction_research_dry_run.py` | 只读独立验收；逐行哈希/业务键/决策时点/业务不变量/跨文件 symbol_count/自引用哈希（10 项测试通过；决策值自模块导入，D6 翻转无需改） |
| `reports/stk_auction_research_dry_run_20250116_20260806_06f202f6c88b_20260808_010243/` | 竞价研究层 v1 基线 dry-run 产物（`post_close_only`）；manifest SHA-256 `9d44e9ea...4440f`；验收器正式验收通过（2026-08-08 提交 `4b1e69f`） |
| `reports/stk_auction_research_dry_run_20250116_20260806_0711cb4530b7_20260811_115551/` | D6 后 pre_open 重跑 dry-run 产物（`decision_time_scope=pre_open`、`eligible_pre_open=true`、`pit_safe_historical_claim=true`）；manifest SHA-256 `8c47f8b5...f1920c4`；独立验收通过（2026-08-11，冻结提交 `0711cb4`，数据库写入 0） |
| `tests/test_stk_auction_research_dry_run.py` | 已通过；17 项离线测试（口径、排名、决策时点、CSV 哈希一致性；D6 后决策字段断言改为 `pre_open`） |
| `tests/test_verify_stk_auction_research_dry_run.py` | 已通过；10 项验收器离线测试（合法通过 + 9 类篡改/违规拒绝） |
| `docs/KPL_CONCEPT_CONS_RESEARCH_V1.md` | `kpl_concept_cons` 研究层 v1 设计：题材强度/同题材梯队/板块扩散、决策时点隔离、审计指标 |
| `schemas/kpl_concept_research_v1.json` | v1 机器可读字段顺序、事件映射、梯队排序与解析规则 |
| `scripts/kpl_concept_research.py` | 离线可测计算模块：事件聚合、题材指标、梯队排序、行哈希 |
| `scripts/build_kpl_concept_research_dry_run.py` | 已执行；只读 dry-run 构建器；无 `--apply`、只读事务、按交易日流式输出三份 gzip CSV + summary/audit/manifest（2026-08-07 提交 `cd2c8dc` 全区间完成，442 日 / 5,797,348 行，数据库写入 0） |
| `scripts/verify_kpl_concept_research_dry_run.py` | 只读独立验收；逐行哈希/业务键/决策时点/业务不变量/manifest 自引用哈希（9 项测试通过） |
| `reports/kpl_concept_research_dry_run_20241014_20260806_cd2c8dcfee0d_20260807_234604/` | 研究层 v1 全区间 dry-run 产物；manifest SHA-256 `7e5af18d...a3ee2c`；验收器正式验收通过（2026-08-08 提交 `e7c720b`） |
| `tests/test_kpl_concept_research_dry_run.py` | 已通过；23 项离线测试（口径、梯队、决策时点、CSV 哈希一致性、向量化哈希等价性、空市场日回归） |
| `tests/test_verify_kpl_concept_research_dry_run.py` | 已通过；9 项验收器离线测试（合法通过 + 8 类篡改/违规拒绝） |
| `tests/test_stk_auction_publication.py` | 已通过；9 项发布链路离线测试（门禁、回滚默认、精确确认、篡改检测） |
| `schemas/limit_event_normalized_v1.json` | v1 机器可读字段顺序、标签映射、阈值和排除规则 |
| `sql/limit_event_normalized_v1_source.sql` | 纯 SELECT 双源聚合；不创建临时对象、不写数据库 |
| `scripts/limit_event_normalized.py` | 可测试的逐行规范化、冲突、占位和未来信息隔离逻辑 |
| `scripts/build_limit_event_normalized_dry_run.py` | 独立只读入口；只生成本地哈希资产，无 `--apply` |
| `scripts/verify_limit_event_normalized_dry_run.py` | 已执行并通过（提交 `991c941`，绑定冻结提交 `1c582f6`）：逐行复算 CSV 哈希、清单/汇总/权限勾稽与零写入门禁；manifest SHA-256 `f960288d...dce19` |

## 策略版本与验证

| 资产 | 用途 |
|---|---|
| `docs/STRATEGY_BACKFILL.md` | 版本化策略 dry-run 与发布 |
| `docs/STRATEGY_EXECUTION_BACKTEST.md` | 可成交口径、T+1、成本和排除规则 |
| `docs/STRATEGY_EXECUTION_BASELINE_20260729.md` | 第一轮 131 日基线结论 |
| `scripts/backfill_strategy_picks.py` | 历史策略只读重算 |
| `scripts/publish_versioned_strategy_picks.py` | 向独立版本表发布，不覆盖原策略表 |
| `scripts/backtest_strategy_execution.py` | 版本化策略只读可成交回测 |

## 数据库资产

| 资产 | 用途 |
|---|---|
| `sql/schema.sql` | 新环境参考结构；通过 `\ir` 引用阶段 B 规范迁移模块 |
| `sql/migrations/001`–`007` | 已有完整性、连板和策略版本迁移 |
| `sql/migrations/008_create_limit_event_raw_schema.sql` | 阶段 B 已执行迁移 |
| `sql/migrations/009_create_fut_daily.sql` | 趋势线已执行迁移（2026-08-23）：新增 `fut_daily` 商品期货主力连续日线表（AU.SHF/CU.SHF，2010+ 共 8080 行） |
| `sql/verify_restore.sql` | 独立恢复库验收 |
| `sql/reconcile_report.sql` | 指定交易日生产源对账 |
| `tests/` | 默认离线测试；PostgreSQL 集成测试需显式开启 |

## 继承规则

1. 先读 `PROJECT_STATUS.md`，确认“已编写”“已 dry-run”“已执行”的差异。
2. 任何字段或单位变化同步数据字典、设计文档、参考 schema、迁移和测试。
3. 任何生产数据库状态变化同步变更记录、项目状态和对应执行手册。
4. 报告或策略引用数据时记录 Git 提交、脚本 SHA-256、日期范围和清单哈希。
5. `archive/`、`scripts/archive/` 和根目录旧实验脚本不属于正式调用链。
