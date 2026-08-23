# 策略台账（一页总览，2026-08-17 起维护）

> 本页是所有策略线的**单一入口**：现役策略、研究线、硬边界、否定登记。
> 详细证据见各线设计文档（`docs/TECHNICAL_INDEX.md` 有全量索引）。
> 维护规则：任何策略线的新增/冻结/否定/状态变化，必须同步本页 +
> `CHANGELOG.md` + `PROJECT_STATUS.md`。

## 1. 现役策略（三条前向线并行；M6 v2 冻结只读）

| 线 | 定位 | 状态 | 判定线 | 空仓规则 | 买卖点 | 前向判据 | 核心文档 |
|---|---|---|---|---|---|---|---|
| **M6 v2** | 慢而稳守住本金（冻结，只读不改） | 前向模拟中（20260814 首日：空仓日） | L1 首板 × 题材领涨 × 首封早(≤111039.0)；不过热 | 大盘 up 空仓 + 过热（最高板≥7）空仓 | T 日涨停排队买 → T+1 开盘卖，成本 20bp；一字板不可买 | ≥40 交易日 / ≥30 笔可成交 / ≥2 自然月；g6 竞价偏差 | `docs/M6_FORWARD_SIM_DESIGN.md`、`docs/M6_RUN_DAILY_RUNBOOK.md`、`docs/M6_DAILY_CHECKLIST.md` |
| **S2-6 A线** | 速翻倍研究线（与 M6 并行、互不影响） | 前向模拟中（20260814 首跑：a1 信号 1 笔=金田股份 601609.SH） | a1=封单强(≥当日 eligible 中位)×题材扩散≥3×首封早；a2/a3/a4/b1 并行记账 | **全环境交易（无空仓）**；up/热环境最强 | 同 M6（T 日涨停排队买 → T+1 开盘卖，20bp；一字板不可买）＋**V1(2%) 条件退出并行记账**（T+1 开盘≥挂单价×1.02 → 持有至 T+2 开盘卖，研究线不参与判定） | ≥40 交易日 / ≥30 笔可成交 / ≥2 自然月；9:25 人工竞价记录；cond_* 列逐日记账 | `docs/S2_6_FORWARD_DESIGN.md`、`docs/S2_6_RUN_DAILY_RUNBOOK.md` |
| **S2-7 BC1** | 题材份额扩散 × 大单净卖压反转（并行探索新线） | 前向记录启动（20260814 首跑：a1=1 / bc1=0 / signals=0） | BC1=A1 × 领涨题材份额日变化≥0.0161 × lg_imb≤0；全环境 | 全环境交易（无空仓） | 同 M6（T 日涨停排队买 → T+1 开盘卖，20bp；一字板不可买） | ≥40 交易日 / ≥30 笔可成交 / ≥2 自然月；9:25 人工竞价记录 | `docs/S2_7_FORWARD_DESIGN.md`、`scripts/s2_7_daily_signal.py` |

> 判定线因子口径（首封早 / 封单强 / 题材扩散≥3 / 题材领涨 / L1 分层 / BC1 两因子）
> 已统一沉淀在 `scripts/strategy_terms.py`，三份每日报告（Excel sheet + markdown
> 速览卡）均直接引用该口径并附【判定线口径】定义块，避免各线口径漂移。

样本内参照（非承诺）：M6 v2 = 71 笔 +1.65%/PF 4.58/回撤 −2.4%；A线 a1 = 1126 笔
+2.26%/PF 7.88/回撤 −12.4%（S2-5 门禁口径）；BC1 = 467 笔 +2.57%/PF 9.95/
盈亏比 3.44/回撤 −7.0%（B×C 预登记组合，样本内非承诺）。

## 2. 研究线 / 证据结论（喂给上面策略，暂不交易）

- **S2-3dim 三因素诊断**：大盘×题材×个股“有结构”——封单强/扩散≥3/首封早/题材
  领涨/情绪热均为正方向；最优格 up×扩散≥3×封单强 n=938 +2.31%/PF 9.06/回撤 −9.2%。
- **S2-5 门禁预检**：A1/A2/A3/A4/B1 五条结构线全过 e1–e6；封单×扩散是回撤控制关键；
  环境（up/热）是增强项非必要条件。
- **S2-条件退出预检（2026-08-17 跑批）**：翻倍候选线（L1+首封早+反转30%）上
  V1(2%)（T+1 开盘≥挂单价×1.02 → 持有至 T+2 开盘卖）Δ+0.51pp/右尾 40.9%→58.2%/
  回撤 −14.8%/月度 7/10，**通过探索性判定线，登记「速翻倍候选条件退出」**；
  base（M6 v2）线全部变体差于 V0，M6 v2 不动。2026-08-17 用户拍板：**A线前向
  并行记账 V1(2%)**（s26/trades.csv cond_* 列，40 日后按证据决定是否升级）。
  详见 `docs/S2_COND_EXIT_PRECHECK.md`。
- **B×C 组合 + A 仓位层预检（2026-08-17 跑批，只读 0 写库）**：A 仓位层结论=
  固定双槽/回撤降杠杆 Calmar 最高（半 Kelly/波动率目标降回撤但收益降更多，且
  绝对值 `final=302x` 仅是 A 层无持仓期 mark-to-market 的相对排序，不是真实
  预期）；B 题材生命周期冻结阈值 `theme_min_age_days=146.0` /
  `theme_lead_hot_num_mom=0.0449` / `theme_lead_share_delta=0.0161`；
  C 资金流单因子 `net_mf_ratio` 无方向、`lg_imb` 低组 +1.40% vs 高组 +1.06%
  呈反转方向；叠加 A1 后 `A1+lg_imb≤0` n=808 +2.39%/PF 8.56/回撤 −12.4%。
  B×C 组合 8 条全过，**推荐 A1+B_SHARE+C_LG_NEG（=S2-7 BC1）**。
  详见 `docs/S2_7_FORWARD_DESIGN.md`。
- **Regime 分层预检（2026-08-19 跑批，只读 0 写库）**：按生产
  `mom20_pct`（up/range/down）分段验证 A1–A4/B1/CTL。核心证据：A1 三段全过
  e1–e6（down n=211 +1.83%/回撤 −10.1%），B1 在 range/down 均过（down
  n=190 +1.68%/−10.1%）；REF 母样本与 CTL 在 down 段回撤 −55.2%/−34.6%
  不过 e4；候选 `ma60` 的 down 段仅 34 日，所有线只能因 e6 不认证；
  `breadth_z20` down 段 130 日样本最足。**结论=down 不是 A1/B1 死亡区，
  风险集中在无封单×扩散过滤的 CTL；制度开关/仓位层暂不落地，待前向证据**。
  详见 `docs/REGIME_SPLIT_PRECHECK.md`。
- **趋势/主升浪线（2026-08-20 已拍板；标注器/PRECHECK/回测 v1/v2/v3 已跑批，技术/基本面分支均证伪，整线封存）**：抓紫金式主升浪
  （商品周期驱动 + 业绩 + 板块共振），与打板线正交的第二策略族（up 段吃主升，
  持有周–月）。交接文档 `docs/TREND_MAIN_WAVE_KICKOFF.md`；标注器设计已拍板
  `docs/TREND_MAIN_WAVE_ANNOTATOR_DESIGN.md`（W1=250日新高+60日内+40%/回撤≤15%/
  ≥10日，D1–D6 按推荐落地）。脚本 `scripts/trend_main_wave_annotator.py` +
  `tests/test_trend_main_wave_annotator.py`（11 项离线测试通过，只读 0 写库）。
  **候选池例外**：非事件策略，不沿用 board_ladder v2 候选层，已按「全 A 标注 +
  流动性分层、回测池暂定 amount_ma20≥2亿」登记。修复后跑批 W1=7017 波/真启动
  base rate 2.12%（2021–2023 已从 1/10/1 恢复为 424/70/218），证据见
  `docs/TREND_MAIN_WAVE_ANNOTATOR_EVIDENCE.md`。
  **PRECHECK**：设计已拍板 `docs/TREND_MAIN_WAVE_PRECHECK_DESIGN.md`
  （真启动=W1 波段 t0 / 假突破=非重叠未确认锚点；P1=amount_ma20≥2亿主口径；
  价格/量能/MA/行业共振特征）；脚本 `scripts/trend_main_wave_precheck.py` +
  `tests/test_trend_main_wave_precheck.py`（6 项离线测试通过）已跑批。结论：
  `prior_base_days`（长平台）+ `volume_ratio`（突破放量）+ 相对行业低位 + up
  环境，P1 真启动率从 2.42% 提到 9.97%（lift 4.13×）且不牺牲真波段 payoff；
  证据见 `docs/TREND_MAIN_WAVE_PRECHECK_EVIDENCE.md`。
  **回测（最简信号）**：设计已拍板 `docs/TREND_MAIN_WAVE_BACKTEST_DESIGN.md`
  （信号=冻结阈值 P1 门禁；T+1 开盘买；trail15 主离场；15bp；walk-forward）；
  脚本 `scripts/trend_main_wave_backtest.py` + `tests/test_trend_main_wave_backtest.py`
  （18 项离线测试通过，只读 0 写库）已跑批。结论：P1:trail15 n=1866、
  mean +1.83%/PF 1.232/盈亏比 2.394，过 e1/e2/e3/e5/e6，**但 e4 组合回撤
  −99.5% 惨败**（根因=无持有期 regime 离场，熊市反弹反复开仓流血）；证据见
  `docs/TREND_MAIN_WAVE_BACKTEST_EVIDENCE.md`，下一步=加 regime 离场（大盘/指数
  转 down 或跌破 MA60 清仓）后重跑。
  **回测 v2（regime 离场 + 并发上限）**：设计已拍板
  `docs/TREND_MAIN_WAVE_BACKTEST_V2_DESIGN.md`（A=持有期 regime 离场：ma60 六阶段
  down / state 20 日动量 down；B=并发上限 cap∈[10,20] + 固定资金 1/cap）；脚本
  `scripts/trend_main_wave_backtest_v2.py` + `tests/test_trend_main_wave_backtest_v2.py`
  （8 项离线测试通过，只读 0 写库）已跑批。结论：A+B 把组合回撤从 v1 −99.5% 收到
  −35%~−71%，**但全表 e4 仍不过（≥−30%）**；主口径 P1:trail15:ma60@10 成交 464、
  mean +1.17%/PF 1.171/盈亏比 2.246/max_dd −71.4%（峰值 2015-06-03 → 谷值
  2025-06-20 十年水下）；最接近 P3 −34.8%、P0 −37.0%。证伪的是「纯价格/量能/
  行业共振」技术分支，原 thesis 的商品周期 + 业绩维度尚未进入信号；证据见
  `docs/TREND_MAIN_WAVE_BACKTEST_V2_EVIDENCE.md`。**已拍板走 A=回补基本面/商品周期
  共振**：数据盘点确认 `fina_indicator` 仅 6 期（20231231 起，缺期且
  20250930/20251231 的 ann_date 全 NULL）、无商品期货表；已编写历史回补脚本
  `scripts/backfill_fina_history_dry_run.py`（财务 2017Q1 起）与
  `scripts/backfill_fut_daily_dry_run.py`（沪金/沪铜 2010 起）+ 建表迁移
  `sql/migrations/009_create_fut_daily.sql`。**已执行回填**：期货 AU.SHF/
  CU.SHF 2010+ 各 4040 交易日（共 8080 行）；财务 2017Q1 起 31 期 75369 行
  （总 37 期 106724 行）。**共振 PRECHECK 已拍板并落地**：设计
  `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_DESIGN.md`（D1–D6），脚本
  `scripts/trend_main_wave_fundamental_precheck.py` + 离线测试（15 项），已跑批。
  结论=基本面/商品周期共振无增量：`commodity_up` 各池 lift 0.95–0.99×（黄金
  高动量档反而真启动率最低），`resource_commodity_up` 系统性弱于静态
  `is_resource`；业绩侧 `netprofit_yoy`/`tr_yoy` 顶档仅 ~1.2× 弱 lift、`roe`
  无单调，且全锚点 `fwd_ret_60` 中位仍负。唯一弱信号=静态资源行业
  ~1.2–1.5× lift（绝对率 ~3%、fwd60 −8.65%），留档为弱先验、不可单独交易。
  按设计 §5 口径封存该分支；证据见 `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_EVIDENCE.md`。
  下一步=回归 regime 离场（v2 A 路径已把 e4 回撤从 −99.5% 收到 −35%~−71%）
  或封存技术分支。
  **回测 v3（更快 regime 离场）**：设计已拍板 `docs/TREND_MAIN_WAVE_BACKTEST_V3_DESIGN.md`（D-v3-1..7：主 regime=ma20
  close<MA20，敏感 ma10/ma20s/state10(10日动量≤−2%)，ma60 基线；离场 trail15 主/trail20/label_exit；池 P1 主/P0/P3；并发 10 主/20 敏感；
  硬停=全表 e4 仍不过 −30% 则封存整线）；脚本 `scripts/trend_main_wave_backtest_v3.py` +
  `tests/test_trend_main_wave_backtest_v3.py`（10 项离线测试通过），已跑批。
  结论=更快 regime 离场仍不可交易，触发硬停封存整线：主口径 P1:trail15:ma20@10
  max_dd −62.5%（v2 ma60 −71.4%），P1 无一线 e4 过 −30%；唯一 e4 过的
  P0/P3:trail15:ma10 中位持有仅 5–6 日、PF 1.30/1.42、近三年 mean 近零
  ——是退化快翻转而非主升浪。证据见 `docs/TREND_MAIN_WAVE_BACKTEST_V3_EVIDENCE.md`。
  **超级周期择时 PRECHECK（新证据设计，重开路线）**：改入场门为「超级周期先行、
  突破后行、平时空仓」。设计已拍板 `docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_DESIGN.md`
  （S1 主=指数 close>MA200 且 MA50>MA200；S2/S3 敏感；S0 参照；窗口=连续
  满足且 ≥60 交易日；判据=覆盖 ≥50% 真启动 × inside lift≥1.2× × 无 lookahead）；
  脚本 `scripts/trend_main_wave_supercycle_precheck.py` + `tests/test_trend_main_wave_supercycle_precheck.py`
  （12 项离线测试通过），已跑批。结论=不过判据，封存此路线：S1 覆盖 71.1%
  真启动但 P1 主口径 lift 仅 1.198×（<1.2×）、fwd60 仍 −8.6% 且 2016/2017/
  2018/2019/2020/2024 六年逐年反向；S0（up 连续≥60 日）lift 2.43× 但覆盖仅
  12.3% 且漏掉 2015/2020–2021。证据见 `docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_EVIDENCE.md`。

## 3. 硬边界（不要再研究 / 不要改动）

- **冻结**：M6 v2 判定线、空仓规则、买卖点——只读不改（用户 2026-08-16 拍板）。
- **已封口**：退出基准 = T+1 开盘卖（M6 v2 判定口径；A线 V1(2%) 条件退出仅为
  并行记账研究线，不参与判定）；买点 = T 日涨停排队买（T+1 竞价买/开盘买为负收益，
  已否定）。
- **已否定登记**：连板线（L2∪L3 整体负收益）、反转/量比/炸板率低等一批叠加筛选
  （无稳定增益）；**趋势/主升浪线（紫金式）**——标注器→技术 PRECHECK→回测
  v1/v2/v3→基本面/商品周期共振 PRECHECK 全链路跑完，技术信号 e4 全表不过
  （最快 −21.7% 是持有 5 日的退化快翻转）、商品周期/业绩共振无增量，整线
  封存。再次提出必须带**新的证据设计**，不能重复已跑过的假设。
- **候选层**：board_ladder v2（L1/L2/L3，N∈[1,4]，eligible≈6085）为统一地基，
  新线沿用，不另起候选池（除非有明确理由；趋势/主升浪线=已登记的非事件例外，
  见 §2）。

## 4. 研究纪律（新对话/新方向必须遵守）

1. 目标：在门禁回撤上限内最大化几何增长；任何新线过门禁 e1–e6（mean>0 / PF≥1 /
   盈亏比≥1 / 回撤≥−30% / 样本 / 日历）。
2. **前向验证是唯一兑现路径**：样本内结构 ≠ 可交易；至少 2 个真实自然月。
3. 环境约束：沙箱不能连数据库（DB 命令由用户在终端执行并贴回输出）；git commit
   由用户执行；离线测试用 `venv/bin/python -m unittest`（无 pytest）。
4. 汇报用中文自然语言；发现与直觉相反的证据也要诚实记录。
5. 所有工具只读数据库（`transaction_read_only=on`），0 写库。

## 5. 操作入口

- 每日：`venv/bin/python run_daily.py <T>`（数据 + 复盘 Excel + M6/A线/BC1
  明日策略三线 Excel 一条龙）。
- 三线 Excel：`reports/复盘_<T>_专业版_明日策略_三线.xlsx`（总览 → M6 两 sheet →
  A线 两 sheet → BC1 两 sheet，每 sheet 顶部有策略线标注）。
- 策略环节单独跑：`venv/bin/python scripts/run_strategy_daily_flow.py --database stock_db --date <T>`。
