# 变更记录

本项目从 2026-07-28 开始使用本文件记录架构、数据口径和生产行为变化。更早的实验脚本保留在 `archive/` 和 `scripts/archive/`，不作为正式运行入口。

## 2026-09-24

### 日流水线自动恢复、可观测性、性能和策略准入

- `kpl_list` 默认线性退避重试两次；新增 `recover_daily_sources.py`，仅在四源齐全后重建正式复盘、AI 提示词和三线工作簿。
- 新增原子运行清单（run_id、Git 指纹、源状态、步骤耗时、缺口、最终状态）；四源 Git 门禁只豁免六个运行记录 CSV。
- 定时入口取消自动 Git 提交；BaoStock 超时改为 60s/30s 且可配置；财报默认公告日增量，日报题材排名由三次重算降为一次。
- 新增 Excel 产物结构质量门和机器可读策略准入规则；增加相应离线测试。

## 2026-09-15

### 预览交易历史隔离与 M6 正式进度口径修复

- 将仍在三条正式 `trades.csv` 中的 75 条预览来源记录按业务键迁移到受 Git 跟踪的
  `preview_trades_history.csv`：M6 20 条、S2-6 47 条、S2-7 8 条。档案保留全部
  原字段、人工覆盖、来源信号文件、预览标记、归档原因和日期；其中人工 72 条、自动
  3 条，真实成交输入字段均为空。迁移前原表备份到忽略目录
  `backups/preview_history_isolation_20260915T115512/`。
- 正式交易表与预览档案逐表行数勾稽、业务键唯一且互斥；未来回填继续由 2026-09-14
  落地的入口过滤阻止预览记录重新进入。
- `m6_progress_report.py` 仅统计 20260817 起、非预览、冻结 v2
  `main_l1_f4` 范围；修复跨 CSV 合并把 `preview=1` 提升成 `1.0` 后漏判的问题。
  当前真实正式口径为 6 个回放交易日、0 笔正式成交，不再使用预览或旧 v1 样本。
- 新增预览日、起始日期和非 v2 交易过滤回归，以及三个历史档案的静态完整性测试。

## 2026-09-14

### 仓库审计修复：预览隔离、冻结口径、写入边界与可复现测试

- 三条交易回填链统一拒绝 `preview=1/true/yes` 信号进入正式 `trades.csv`；缺少
  `preview` 列的历史正式资产保持兼容。M6 常规回填默认选择升级为冻结口径
  `main_l1_f4`，历史窗口证据模式仍显式保留旧 `main` 语义。
- 精确清理 9 条无真实成交字段的自动污染记录：M6 5 条（含 20260911 旧 v1 与
  20260914 预览）、S2-6 3 条、S2-7 1 条；人工来源记录全部保留，清理前六个 CSV
  备份到忽略目录 `backups/audit_fix_20260914T235351/`。
- `run_daily.py` 手工运行默认不再修改 Git 历史；仅显式传入
  `--auto-commit-running-records` 才提交六个运行记录 CSV，定时入口显式选择原行为。
- `--database` 与 `STOCK_DB_URL` 目标库不一致时在首个数据库写入前失败，避免一次
  运行跨库写入。
- 新增锁定的运行/开发依赖清单和 GitHub Actions 单元测试工作流；补充预览隔离、
  M6 v2 选择、默认不自动提交及数据库目标一致性回归测试。

## 2026-08-23
### 三线报告补「判定线口径」术语定义（首封早/封单强/题材扩散等）

- 新增 `scripts/strategy_terms.py`：M6 v2 / S2-6 A线 / S2-7 BC1 三份每日报告的
  判定线因子口径单一事实来源（纯常量、可离线测试），`FACTOR_DEFINITIONS` +
  `glossary_lines()` + `M6_GLOSSARY` / `A1_GLOSSARY` / `BC1_GLOSSARY`。定义与
  实现逐字段对应：首封早=ll_first_time≤111039.0（11:10:39 前首封）、
  封单强=ll_fd_amount/ll_amount≥当日 eligible 中位数（seal_med）、
  题材扩散≥3=所属任一题材当日涨停成员数 u_member_count≥3、题材领涨=当日
  u_market_share 最大题材内 concept_u_rank==1、L1=board_streak=1、
  BC1 两因子=theme_lead_share_delta≥0.0161 × lg_imb≤0。
- `scripts/run_m6_daily.py`：Excel 在【信号清单】前新增【判定线口径】块，
  markdown 速览卡新增「## 判定线口径」小节。
- `scripts/run_s2_6_daily.py` / `scripts/run_s2_7_daily.py`：`DIFF_LINES` 末尾
  追加「—— 术语口径 ——」+ A1/BC1 术语表（sheet 差异对照与速览卡共用）。
- 新增 `tests/test_strategy_terms.py`（5 项离线测试通过）：术语表非空唯一、
  BC1⊇A1、M6⊆A1、字段引用齐全、未知键报错。

### 趋势/主升浪线：PRECHECK 设计拍板并实现（只读 0 写库，已跑批）

- 新增 `docs/TREND_MAIN_WAVE_PRECHECK_DESIGN.md`：在标注器 250 日新高锚点 t0
  上做「真启动 vs 假突破」特征预检。真启动=W1 波段 t0；假突破=非重叠未确认锚点
  （`wave_id=""` 且 `inside_wave=False`）；波内锚点排除。主口径候选池
  P1=`amount_ma20_yi≥2亿`，敏感性 P2≥5亿/P3<2亿/P0 全 A；特征=ret20/60/120/250、
  MA20/60/120/250 乖离与多头排列、prior_base_days、amount_ratio、
  daily_basic 换手/量比/流通市值、行业 ret20/60 中位数与相对强弱；只做分档
  true_rate lift + fwd_ret(20/40/60/120)，不引入 ML、不定 e1–e6 收益门禁。
  用户按推荐 D1–D6 拍板。
- 新增 `scripts/trend_main_wave_precheck.py`（只读 0 写库）：读标注器
  `wave_events.csv.gz`/`breakout_attempts.csv.gz` 打 true/false/interior 标签，
  流式读 `daily_price` 算启动日特征，`tdx_industries`×`daily_price` 算行业
  ret20/60 中位数，`daily_basic` 按 (ts_code,trade_date) 精确批量读换手/量比/
  流通市值；输出 `reports/trend_main_wave_precheck/<窗口>/` 的
  `feature_bucket.csv.gz`/`summary.json`/`manifest.json`（0600）。
- 新增 `tests/test_trend_main_wave_precheck.py`（6 项离线测试通过）：真/假/
  interior 标签、候选池分层、合成序列特征计算、四分位分档、summary 空/双样本。
- 同步 `docs/STRATEGY_LINES.md` §2 与 `docs/TECHNICAL_INDEX.md`；新增
  `docs/TREND_MAIN_WAVE_PRECHECK_EVIDENCE.md`。
- 全窗口跑批结论（2026-08-23，只读 0 写库）：true=7017 / false=197316 /
  interior=127215。池 base rate P1 2.42% / P2 2.11% / P3 4.03% / P0 3.43%。
  最强区分特征是 `prior_base_days`（长平台）与 `volume_ratio`（突破放量）；
  低自身动量、少 MA 多头、相对行业低位反而更易真启动。P1 候选门禁
  （pbd≥9 × vr≥1.70 × industry_ret20_spread≤0.068 × up）true_rate 9.97%、
  lift 4.13×，且真波段 payoff 不衰减（峰值中位 +57.4%/终点中位 +31.2%）。
  下一步=步骤 3「最简信号+回测」设计。

### 趋势/主升浪线：最简信号回测（只读 0 写库，e4 组合回撤惨败）

- 新增 `docs/TREND_MAIN_WAVE_BACKTEST_DESIGN.md`：D1–D8 已拍板——信号=冻结
  PRECHECK 阈值（P1 × pbd≥9 × vr≥1.70 × spread≤0.068 × up）；T+1 开盘买、
  一字板/停牌/复权缺失不可买；trail15 主离场 + trail10/20/atr20/ma60/label_exit
  敏感性；成本单边 15bp（敏感性 10/20bp）；组合=每笔等额资金逐日 mark-to-market
  等权（不设并发上限）；walk-forward 扩窗年度步进 2015+ OOS。
- 新增 `scripts/trend_main_wave_backtest.py`（只读 0 写库）：读 PRECHECK
  `feature_bucket.csv.gz` 过滤信号，服务端游标流式读 `daily_price` 逐股撮合
  （修复整表缓冲导致 3.7GB WSL OOM），输出 `trades.csv.gz`/`equity_daily.csv.gz`/
  `summary.json`/`manifest.json`（0600）。
- 新增 `tests/test_trend_main_wave_backtest.py`（18 项离线测试通过）：信号过滤、
  label 解析、买卖/离场/复权/跌停顺延/成本/净值回撤/门禁/walk-forward/流式分组。
- 全窗口跑批结论（2026-08-23，只读 0 写库）：P1:trail15 n=1866 mean +1.83%/
  PF 1.232/盈亏比 2.394/中位持有 28 日，过 e1/e2/e3/e5/e6，**但 e4 组合最大回撤
  −99.5% 惨败**（门槛 ≥−30%）。label_exit 最优仍 −86.4%。根因=只有 entry 时点
  up 过滤、无持有期 regime 离场，250 日新高信号在熊市反弹反复开仓流血。
  证据见 `docs/TREND_MAIN_WAVE_BACKTEST_EVIDENCE.md`。下一步=加 regime 离场
  （大盘/指数转 down 或跌破 MA60 清仓）后重跑；walk-forward 暂缓。

### 趋势/主升浪线：回测 v2（regime 离场 + 并发上限，e4 仍全表不过）

- 新增 `docs/TREND_MAIN_WAVE_BACKTEST_V2_DESIGN.md`：D-v2-1..5 已拍板——在 v1
  冻结阈值信号上叠加 A=持有期 regime 离场（ma60 六阶段 down 主口径 / state 20
  日动量 down 敏感性）+ B=并发上限 cap∈[10,20] + 固定总资金每笔等权 1/cap
  （满仓跳过）；离场 trail15/trail20/label_exit；成本 15bp；门禁 e1–e6 +
  中位持有≥15 日。
- 新增 `scripts/trend_main_wave_backtest_v2.py`（只读 0 写库）：复用 v1 信号
  过滤/服务端游标流式撮合/统计，新增持有期 regime 离场与并发上限+固定资金
  组合口径；输出 `reports/trend_main_wave_backtest_v2/<窗口>/` 的
  `trades.csv.gz`/`equity_daily.csv.gz`/`summary.json`/`manifest.json`（0600）。
- 新增 `tests/test_trend_main_wave_backtest_v2.py`（8 项离线测试通过）：regime
  离场过滤、并发上限满仓跳过/固定资金、A+B 统计、回撤、门禁 e1–e6。
- 全窗口跑批结论（2026-08-23，只读 0 写库）：regime down 日 ma60=2007 /
  state=1897。主口径 P1:trail15:ma60@10 成交 464、mean +1.17%/PF 1.171/盈亏比
  2.246/**max_dd −71.4%**（峰值 2015-06-03 → 谷值 2025-06-20，十年水下）。
  **全表 e4 均不过（≥−30%）**：最接近 P3 −34.8%、P0 −37.0%，P1 大票主口径仍
  −71.4%。A+B 把组合回撤从 v1 −99.5% 收到 −35%~−71%，证明 regime 离场确为
  v1 致命伤，但纯价格/量能/行业共振技术分支仍不可交易；原 thesis 的商品周期 +
  业绩维度尚未进入信号。证据见 `docs/TREND_MAIN_WAVE_BACKTEST_V2_EVIDENCE.md`。
  下一步=拍板 A（回补基本面/商品周期共振，推荐）、B（更快 regime 离场）或
  C（封存技术分支）。

### 趋势/主升浪线：基本面+商品周期数据回补（已执行，2026-08-23）

- 数据盘点（只读 0 写库）确认：`fina_indicator` 仅 20231231 起 6 期（缺 20240331/20250331/20250630，20250930/20251231 的 ann_date 全 NULL）；无 `income/cashflow/balancesheet/forecast/express`；无商品期货表；`index_daily` 仅 7 个宽基指数。tushare 期货接口（`fut_daily`/`fut_mapping`）已探测可用，`fina_indicator`/`income` 历史须按 `ts_code` 分批拉取。
- 新增 `sql/migrations/009_create_fut_daily.sql`（已执行）：`fut_daily` 商品期货主力连续日线表（ts_code/trade_date/OHLC/settle/vol/amount/oi/oi_chg）。
- 新增 `scripts/backfill_fina_history_dry_run.py`（默认 dry-run 0 写库，`--apply` 幂等）：回补 `fina_indicator` 2017Q1 起历史报告期，按上市日过滤+分批+保留最新 ann_date+反射表类型 ON CONFLICT DO NOTHING。
- 新增 `scripts/backfill_fut_daily_dry_run.py`（默认 dry-run 0 写库，`--apply` 幂等）：回补 `fut_daily` 沪金 AU.SHF/沪铜 CU.SHF 2010+。
- 新增离线测试 `tests/test_backfill_fina_history.py`（24 项）、`tests/test_backfill_fut_daily.py`（11 项），全过。
- 执行结果（2026-08-23）：`fut_daily` 写入 AU.SHF/CU.SHF 2010-01-01..2026-08-21 各 4040 交易日（共 8080 行）；`fina_indicator` 回填 2017Q1..2025Q2 共 31 个缺失期 75369 行（总行数 31355→106724、37 期），逐期 ann_date/netprofit_yoy 非空率 100%。下一步=「基本面+商品周期共振」PRECHECK。

### 趋势/主升浪线：基本面+商品周期共振 PRECHECK 跑批（无增量，封存）

- 新增 `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_DESIGN.md`（D1–D6）：在技术锚点（`feature_bucket.csv.gz`）上叠加业绩共振（`fina_indicator` 点对点：`ann_date ≤ t0` 最近一期取 `netprofit_yoy/tr_yoy/roe`）+ 商品周期共振（`fut_daily` AU/CU 的 ret20/60 与 close>MA60）+ 资源行业旗标与交互；窗口 2019+ 主口径；P1 主/P0/P2/P3 敏感；只做 true_rate lift + fwd_ret60，不引入 ML、不定收益门禁。
- 新增 `scripts/trend_main_wave_fundamental_precheck.py`（只读 0 写库）：读 `feature_bucket.csv.gz`，`fina_indicator` 与 `fut_daily` 点对点 merge_asof（后向），输出 `feature_bucket_fund.csv.gz`/`summary.json`/`manifest.json`（0600）。
- 新增 `tests/test_trend_main_wave_fundamental_precheck.py`（15 项离线测试通过）。
- 新增 `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_EVIDENCE.md`。
- 跑批结论（2026-08-23，只读 0 写库，min_t0=20190101 锚点 98669）：
  `commodity_up` 各池 lift 0.95–0.99×（`commodity_up=0` 反而更高，黄金高动量档
  真启动率最低）；`resource_commodity_up` 1.03–1.40× 系统性弱于静态
  `is_resource`（1.16–1.49×）；业绩 `netprofit_yoy`/`tr_yoy` 顶档仅 1.17×/1.18×、
  `roe` 无单调；全锚点 `fwd_ret_60` 中位仍负。按设计 §5 口径裁决：
  基本面+商品周期共振分支无增量、封存，不进入回测；静态资源行业留档为弱先验。
  下一步=回归 regime 离场或封存技术分支。

### 趋势/主升浪线：回测 v3（更快 regime 离场，已跑批，整线封存）

- 新增 `docs/TREND_MAIN_WAVE_BACKTEST_V3_DESIGN.md`（D-v3-1..7 已拍板）：在 v2 基础上只把指数 regime 离场从 MA60/20 日动量换成「更快」——主口径 ma20（close<MA20），敏感 ma10/ma20s（MA20 斜率确认）/state10（10 日动量≤−2%），ma60 作基线参照；离场 trail15 主/trail20/label_exit；池 P1 主/P0/P3；并发 10 主/20 敏感；动作同 v2（down 当日收盘清仓+不开新仓）；硬停=全表 e4 仍不过 −30% 则封存整条趋势线。
- 新增 `scripts/trend_main_wave_backtest_v3.py`（只读 0 写库）：复用 v2 的apply_regime_exit/trade_daily_map/simulate_portfolio，新增 `build_regime_off_v3` 产出 5 个 regime 的 down 日集合；输出 `reports/trend_main_wave_backtest_v3/<窗口>/`（0600）。
- 新增 `tests/test_trend_main_wave_backtest_v3.py`（10 项离线测试通过）。
- 新增 `docs/TREND_MAIN_WAVE_BACKTEST_V3_EVIDENCE.md`。
- 跑批结论（2026-08-23，只读 0 写库）：regime down 日 ma20=2672/ma10=2695/ma20s=1884/state10=1538/ma60=2007；主口径 P1:trail15:ma20@10 n=639、mean +0.88%/PF 1.221/max_dd −62.5%。P1 无一线 e4 过 −30%（最好 label_exit:state10 −40.5%、label_exit:ma20s −41.1%）；唯一 e4 过的 P0/P3:trail15:ma10（−26.3%/−21.7%）中位持有仅 5–6 日、PF 1.30/1.42、近三年 mean 近零，是退化快翻转而非主升浪。触发设计 §8 硬停：封存整条趋势/主升浪线。

### 趋势/主升浪线：超级周期择时 PRECHECK（新证据设计，已跑批，封存）

- 新增 `docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_DESIGN.md`（已拍板）：把入场门从「250 日新高突破常开」改为「超级周期先行、突破后行、平时空仓」；S1 主=指数 close>MA200 且 MA50>MA200，S2/S3 敏感，S0 参照；窗口=连续满足且 ≥60 交易日；判据=覆盖 ≥50% 真启动 × inside lift≥1.2× × 无 lookahead。
- 新增 `scripts/trend_main_wave_supercycle_precheck.py`（只读 0 写库）：读 PRECHECK feature_bucket.csv.gz + 指数 000001.SH 长周期 regime，按 inside/outside 分桶 true_rate lift + fwd_ret_60 + 覆盖度 + 逐年分布；输出 `reports/trend_main_wave_supercycle_precheck/<窗口>/`（0600）。
- 新增 `tests/test_trend_main_wave_supercycle_precheck.py`（12 项离线测试通过）。
- 新增 `docs/TREND_MAIN_WAVE_SUPERCYCLE_PRECHECK_EVIDENCE.md`。
- 跑批结论（2026-08-23，只读 0 写库）：S1 覆盖 71.1% 真启动但 P1 主口径 lift 仅 1.198×（<1.2×）、fwd60 中位仍 −8.6%，且 2016/2017/2018/2019/2020/2024 六年 inside/outside 真启动率反向；S0（up 连续≥60 日）lift 2.43×、fwd60 转正 +2.09%，但覆盖仅 12.3% 且只抓到 2006–2007/2009。按设计 §5 判据不过，封存超级周期择时路线，趋势/主升浪线维持整线封存。

## 2026-08-20
### 趋势/主升浪线：主升浪标注器设计拍板并实现（只读 0 写库，待跑批）

- 新增 `docs/TREND_MAIN_WAVE_ANNOTATOR_DESIGN.md`：主升浪后视标注器研究设计
  （继承 `docs/TREND_MAIN_WAVE_KICKOFF.md` §6 步骤 1）。数据窗口 2005+（2004
  预热，覆盖 2005–08/2015–16/2018 熊）；复权 `adj_close=close×adj_factor`；
  主口径 W1=250 日新高锚 + 60 日内 +40% / 期间回撤 ≤15% / 最短 10 日 + 峰值
  回撤 −15% 离场；候选池推荐「全 A 标注 + amount_ma20 流动性分层」；买入次日
  开盘、成本单边 15bp（暂定）；产出 wave_events/breakout_attempts/summary 分布。
  2026-08-20 用户按推荐 D1–D6 拍板；数据窗口最终为 `data_start=20030101`
  / `analysis_start=20050101`。
- 新增 `scripts/trend_main_wave_annotator.py`（只读 0 写库）：按 ts_code 流式读
  `daily_price`，全 A 标注 W1/S1/S2（`--variant w1|s1|s2|all`），输出
  `reports/trend_main_wave_annotator/` 下 `wave_events.csv.gz` /
  `breakout_attempts.csv.gz` / `summary.json` / `manifest.json`（0600）；
  `adj_close=close×adj_factor`，锚点前后复权序列缺失即跳过，`stock_basic.list_date`
  过滤上市前，`amount_ma20_yi=amount/100000` 分流动性层。
- 新增 `tests/test_trend_main_wave_annotator.py`（10 项离线测试通过）：W1 确认与
  非重叠抑制、假突破、峰值前回撤过滤、S2 快速启动、market_state 阈值、
  prepare_stock_frame、hash_series、build_summary 空/单波、离场段 adj 缺失截断。
- 跑批加固（2026-08-20）：默认输出目录按窗口隔离
  `reports/trend_main_wave_annotator/<data_start>_<analysis_start>_<end>/`，避免
  不同窗口重跑互相覆盖；离场搜索遇 `adj_factor` 缺失即截断，`ret_to_end` 不再
  因 2026 复权缺失产生 NaN。
- 首轮全窗口跑批结论（2026-08-20，W1/S1/S2，analysis 2005+，只读 0 写库）：
  W1=6318 波 / 289846 锚点 / 真启动 base rate 2.18%；峰值中位 +62.0%、持续
  50 交易日、峰值前回撤中位 −10.7%、终点 +39.1%；启动日 up 72.2% / range 18.2%
  / down 9.5%，流动性 <2亿 75.4% / 2–5亿 16.8% / ≥5亿 7.8%。紫金 601899.SH
  抓到 5 段商品周期主升浪。**数据红旗：2021–2023 波段 1/10/1、锚点 63/463/12
  明显异常，疑似 `daily_price.close` 在该段大面积 0/空，待诊断后复核**；新增
  `docs/TREND_MAIN_WAVE_ANNOTATOR_EVIDENCE.md`。
- `docs/STRATEGY_LINES.md` §2 趋势/主升浪线状态更新为「已拍板，标注器已实现待跑批」，
  并登记候选池例外（非事件策略，不沿用 board_ladder v2）。只读、0 写库、commit 由用户执行。

## 2026-08-22
### 趋势/主升浪线：修复 2021–2023 锚点异常的复权窗口污染

- 首轮全窗口跑批发现 2021–2023 waves/attempts 异常少（W1 波段 1/10/1、锚点
  63/463/12）；诊断确认 300750.SZ 三年 `adj_close` 完整、仅个别单日缺失，排除
  `daily_price.close` 大面积 0/空。
- 根因：`20210330`/`20220809`/`20230201` 三个全市场单日 `adj_factor` 全为
  NULL（`close` 正常）使 `adj_close` 当日为 NaN，旧实现
  `rolling(250, min_periods=250).max()` 加「锚点前后全程有效」红线让单个 NaN
  污染 lookback，普通个股之后约 250 个交易日不产生锚点，2021→2023 连年重复。
- 修复 `scripts/trend_main_wave_annotator.py`：`prior high` 改用
  `adj_close.ffill()` 计算，前向确认窗口 `[t0, t0+W]` 仍严格要求有效；启动前
  20/60 日涨幅与前高平台天数同步改用 ffill 序列，避免特征 NaN。
- `tests/test_trend_main_wave_annotator.py` +1 项离线回归测试
  `LabelStockLookbackGapTest`；11 项全部通过。
- 更新 `docs/TREND_MAIN_WAVE_ANNOTATOR_DESIGN.md` §2 复权红线与
  `docs/TREND_MAIN_WAVE_ANNOTATOR_EVIDENCE.md` 诊断结论并刷新全窗口分布。
- 修复后全窗口重跑（2026-08-22，W1/S1/S2，analysis 2005+，只读 0 写库）：
  W1=7017 波 / 331548 锚点 / base rate 2.12%；2021/2022/2023 波段从
  1/10/1 恢复为 424/70/218，锚点从 63/463/12 恢复为 18348/6564/16374；
  S1=12948 波 / 502691 锚点，S2=6227 波 / 331548 锚点。紫金样例不变。

## 2026-08-19
### 小扩窗评估：冻结策略本体扩到 20241014（`--auction-missing-assume-filled`，已跑批）

- 背景：方案 B（kpl_list.theme 题材重建）候选级对拍证伪后，题材硬墙
  `raw_kpl_concept_cons` 20241014 为冻结策略可回测的最早合法起点；小扩窗
  +约 60 交易日、零成本，可补到 2024-09-24 大涨修复行情尾部（当前 1.5 年
  窗口缺失的「大涨后回落/横盘」形态），先量化新增样本与收益再定 C 或转正。
- `scripts/fill_m6_trades.py` 新增 `--auction-missing-assume-filled`
  （仅 `--window` 重放）：`raw_stk_auction` 20250116 前 T+1 竞价缺失期，
  按交易所价格上限规则（竞价∈[跌停价,涨停价]）默认成交——T 非一字板时
  T+1 按 `up_limit` 挂单必然成交，与现有 filled 语义（竞价≤up_limit 且
  T 非一字板）一致；`auction_price` 留空，net 公式不变。
  `prefill_trade_row` 增 `auction_missing_filled` 参数（纯函数，缺省 False
  保持「待人工」原行为）；audit.json 记 `auction_missing_fill` 与
  `auction_missing_fills` 计数。
- `tests/test_fill_m6_trades.py` +2 项离线测试（竞价缺失默认成交含 net 公式、
  一字板仍不可买）；17 项全过。
- 跑批结论（2026-08-19，三窗重放，只读 0 写库）：扩窗段 20241014..20250115
  （67 日）仅 3 个信号日（20241217/18 range、20250106 down），其余 64 天
  空仓——2024-09-24 大涨修复行情尾巴基本为 up 环境（32/67 日），冻结线
  「市场状态非 up」设计性空仓；3 笔收益 +1.08% mean / PF 2.71 但样本无
  统计意义。全窗 20241014..20260818 vs 基线 20250116..20260818：
  +67 日仅 +3 信号/+3 成交，main 指标几乎不变（mean −1.04% vs −1.13%，
  PF 0.24 vs 0.19）→ **小扩窗不转正，维持方案 C**（20250116 起 +
  前向累积）。口径边界：重放为 v1「main」旧线（非 M6 v2 L1+F4），绝对
  数字≠当前策略表现；v2 ⊂ v1 故转正结论不受影响。详见
  `docs/REGIME_SPLIT_PRECHECK.md` §12.1。

## 2026-08-19
### regime_split_precheck：牛熊制度层前置证据工具（只读 0 写库，已跑批）

- 新增 `scripts/regime_split_precheck.py`：复用 S2-5 门禁与 `s2_exit_precheck.simulate_rows`，
  按 4 套 regime 定义（生产 `mom20_pct` / S2-5 `mom20_close` / `ma60` /
  `breadth_z20`）分 up/range/down，逐段输出 A1–A4/B1/CTL 的 e1–e6 表，
  重点 down 段 e4/e6 与样本量。0 写库，可选 JSON 本地输出（0600）。
- 新增 `tests/test_regime_split_precheck.py`（14 项离线测试通过）。
- 跑批结论（2026-08-19）：生产 `mom20_pct` down 段 A1/B1 仍过 e1–e6，REF/CTL down 不过 e4；`ma60` down 段仅 34 日全不达 e6；`breadth_z20` down 段 130 日样本最足。证据见 `docs/REGIME_SPLIT_PRECHECK.md`；制度开关/仓位层暂不落地。
- 新增 `scripts/regime_forward_tracker.py` + `tests/test_regime_forward_tracker.py`（7 项离线测试通过）：前向三线按 daily_log.market_state 分桶追踪交易日/filled/已退出/realized 收益，当前 M6 down 仅 3 笔、S2-6/S2-7 均 0 filled，全部不足 e5/e6，继续观察不判线。
- 新增 `scripts/regime_history_audit.py` + `tests/test_regime_history_audit.py`（7 项离线测试通过）：指数长历史对比 5 套 regime 定义连续段与已知牛熊阶段，为是否/如何做真牛熊制度层提供证据。跑批结论（2026-08-19，窗口 20100104..20260818 共 4037 交易日，`--start 20100101` 保证 MA250 预热）：生产 `mom20_pct` down 段中位 4 日/单日段 35.9%，**不适合当熊市制度开关**（2018 熊内 down 仅 52%、up 13%）；`ma60` 六阶段对拍全部主导正确（段中位 7.5 日）；`ma250_slope` down 段最长但 2015-16 滞后判 range；2021-24 调整五套定义分歧（range/down 混合）。详见 `docs/REGIME_SPLIT_PRECHECK.md` §11。
- 宏观标签落地（2026-08-19）：`regime_history_audit.py` 增 `--dump-tags`（本地导出 `trade_date/close/pct_chg/mom20_pct/ma60/ma250/ma250_filtered`，0 写库），新增 `ma250_filtered_regime`（ma250 二分类 + 最小 10 日连续段过滤）；`regime_forward_tracker.py` 增 `--index-history` 读取该 CSV，把 ma60/ma250_filtered 作为宏观观察标签并入三线前向分桶。相关离线测试增至 32 项通过。
- 前向宏观标签当前快照（2026-08-19，只读本地）：`ma60`/`ma250_filtered` 下 M6 v2、S2-6 A线、S2-7 BC1 所有段 e5/e6 均为 ✗（最大样本 M6 ma250_filtered up=3 日/3 filled），不形成任何 regime 判定；继续观察，不开制度开关/仓位层。详见 `docs/REGIME_SPLIT_PRECHECK.md` §13。
- 前向追踪自动化（2026-08-19）：`run_daily.py` 末尾新增三线 trades 回填（`fill_m6_trades` / `fill_s2_7_trades` 并入原有 `fill_s2_6_trades`）与 `regime_forward_tracker.py` 只读观察（输出 `reports/regime_forward_tracker_latest.json`）；均为幂等 `allow_fail`，不阻断数据流水线。`tests/test_run_daily.py` 增任务顺序离线测试，相关 37 项测试通过。
- 补充 `scripts/window_coverage_audit.py` + `tests/test_window_coverage_audit.py`（20 项离线测试通过）：特征覆盖清单（完整主升浪/阴跌熊市/震荡市/急牛脉冲/千股跌停/情绪冰点/沸点/多轮周期，代理规则标注 覆盖/部分/缺失）、数据底库起点探测（逐表 rollback 防级联）、情绪周期轮数与月度收益分布；与 regime_split_precheck 分段门禁互补。
- 跑批结论（2026-08-19，窗口 20250116..20260818）：特征覆盖=主升浪（连续 up 58 天）/千股跌停（单日最多 603 家，kpl tag=跌停）/情绪沸点（真实最高板≥7 共 75 天，池内 max_board_height）有样本；**缺真熊市（无连续负月）、急牛（单月最高 +8.4%）、情绪冰点（涨停<30 仅 0.3%）**。数据起点：`raw_kpl_list` 20180102 / `raw_limit_list_d` 20191128 / `daily_price` 19901219 / **`raw_kpl_concept_cons` 仅 20241014（题材因子硬墙）** / `raw_stk_auction` 20250116 / `stock_moneyflow` 20210330。扩窗候选：A) 2018 起验证无题材结构因子（旁证不改冻结线）/ B) 探测 `raw_kpl_concept` 起点、评估 kpl_list.theme 重建早期题材扩散 / C) 维持 1.5 年+前向累积（最保守）。详见 `docs/REGIME_SPLIT_PRECHECK.md` §9。

- 新增 `scripts/probe_kpl_theme_rebuild.py` + `tests/test_probe_kpl_theme_rebuild.py`（7 项离线测试通过）：kpl_list.theme 重建题材扩散可行性探测（只读 0 写库；SQL join `cons.con_code=kpl.ts_code` 优先，pandas 兜底+格式诊断）。
- 跑批结论（2026-08-19，重叠窗口 20241014..20260728 覆盖 435 日）：`kpl_list.theme` 2018+ 填充率 ≥98.8%（2021–2026=100%）；扩散≥3 旗标一致率 **98.9%**（≥95% 门槛）→ **题材硬墙可拆**；但 top_count 系统性正偏（theme−cons 中位 ≈ +5，5 个分歧日均为 theme≥3 而 cons<3），`theme_leader`/候选行级 ge3 需候选级对拍后再定。详见 `docs/REGIME_SPLIT_PRECHECK.md` §10。
- 新增 `scripts/backfill_index_daily_dry_run.py` + `tests/test_backfill_index_daily.py`（17 项离线测试通过）：000001.SH `index_daily` 长历史补数（默认 dry-run 0 写库；`--apply` 用 `INSERT ... ON CONFLICT DO NOTHING` 只补缺、不覆盖库内已有行；按年分块拉取、逐块校验，库内已有行 close/pct_chg 一致性抽查；运行 JSON 落盘 reports/ 0600）。背景：`index_daily` 库内仅 20200102 起，`regime_history_audit` 与扩窗后策略 market_state 均需 2020 前指数日线；补数后可跑 2014+ 指数长历史标定。
- `crossval_kpl_substitute.py` 新增 `--theme-sub` 模式 + `tests/test_crossval_theme_substitute.py`（5 项离线测试通过）：候选级对拍「题材重建 vs 完整口径」——sub 侧事件层与完整口径完全相同，仅概念层改用 kpl_list.theme 重建（theme 多值拆分、成员=tag=涨停、hot_num=0）；逐候选对比 theme_leader/theme_diffusion_ge3 及 a1–b1/m6 信号，量化题材源切换对判定线的实际影响（不含 bc1；kpl 缺席日跳过）。前置结论：重叠窗口日级扩散≥3 一致率 98.9%（`probe_kpl_theme_rebuild`），本模式补候选级证据。
- 跑批结论（2026-08-19，`crossval_kpl_substitute --theme-sub`，窗口 20241014..20260818 共 448 日）：候选级行级一致率 42.58%（差异全为 concept 类），信号级一致率 a1=62.15% / a2=8.88% / a3=70.45% / a4=63.21% / b1=61.03% / m6=10.89%，全部远低于 95% 门禁 → **kpl_list.theme 重建题材因子不可行**（日级代理 98.9% 是误导：theme 为涨停股动态标签 vs cons 静态成分，候选归属/领涨判定系统性不同）。题材硬墙 20241014 为源端硬墙（20241008–11 探测 API 为空）无法回填 → 冻结策略本体无法扩窗到 2024-10 前；后续方向：A 无题材结构因子旁证 / C 维持+前向累积（推荐）/ 换题材源（ths 概念）需另做对拍。详见 `docs/REGIME_SPLIT_PRECHECK.md` §10.3。
## 2026-08-19
### 方案 A 落地：kpl_list 缺席 → 替代口径预览预案（T 晚出策略，9:25 复核；预览≠下单依据）

- 拍板（2026-08-19）：对拍 v3（run-window NTM 规则 + 日线 is_limit 补齐 has_u，
  已修“规则排除行不得 dp 兜底”bug）后 Aug 短窗口 a1 信号一致 98.08% / m6 vacuous；
  全窗口 a1 93.71%、m6 84.62%。**不因操作便利改冻结策略本体**（拒绝方案 B 改
  seal_med 口径），采用方案 A：替代口径只出“预览预案”，9:25 完整口径到达后
  正式信号覆盖复核，实际下单永远以完整口径为准。
- 新增 `scripts/kpl_substitute_preview.py`（只读 0 写库）：`kpl_day_row_count` /
  `preview_required` / `substitute_day_artifacts`——单日替代口径完整装配
  （事件层重建 + 概念层替代事实 + 派生上下文），与 crossval 对拍逐字同源；
  `ensure_preview_column` / `preview_note` 纯函数。
- 信号生成器（`m6_daily_signal.py` / `s2_6_daily_signal.py` /
  `s2_7_daily_signal.py`）：自动检测 kpl 缺席 → 替代口径出预览信号；
  **SIGNAL_COLUMNS 增 `preview` 列（row_hash 之前，纳入行哈希）**，preview=1 为
  预览、0 为正式；daily_log notes 标注“kpl缺席预览：待9:25完整口径复核，
  预览≠下单依据”；打印醒目预览警示。
- 编排器（`run_m6_daily.py` / `run_s2_6_daily.py` / `run_s2_7_daily.py`）：
  原“缺则停”改为**仅 raw_kpl_list 缺席 → 预览模式**（其余源仍缺则停）；
  Excel/速览卡顶部红字预览警示；**预览日不预登记 trades 行**（9:25 复核后正式
  预填）；`fill_m6_trades.daily_signal_frame` 增 `use_substitute` 参数。
- 验收器（`verify_m6_daily_signal` / `verify_s2_6_daily_signal` /
  `verify_s2_7_daily_signal` / `verify_run_m6_daily`）：按库内 kpl 状态独立复算
  （缺席→替代口径），校验 CSV `preview` 标记与库态一致；`check_schema` 兼容
  无 preview 的历史产物（自动补 0，哈希按其实际列复算）；预览日 trades 期望=0 行。
- `run_strategy_daily_flow.py` 失败提示更新：kpl 缺席已降级为预览（不中断），
  其余源仍缺则停。
- 测试：新增 `tests/test_kpl_substitute_preview.py`（12 项：预览纯函数/三线契约
  含 preview/哈希纳入 preview/no-preview 兼容/替代事件端到端纯链路）；
  `test_verify_m6_daily_signal` 增 no-preview 兼容 1 项并修正 legacy 模拟
  （含 preview 列）。全量离线回归 **986 OK / 4 skipped**。
- 文档：`docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.2.1 改写为“四源缺口应急→预览预案
  （方案 A）”全流程（当晚 22:30 跑出预览 → 次日 9:25 前重跑覆盖为正式）；
  `PROJECT_STATUS.md` / `docs/TECHNICAL_INDEX.md` 登记。
- **首个真实闭环（2026-08-19，T=20260818）**：kpl_list 20260818 源端傍晚补发
  （probe 365 行：涨停80/炸板25/跌停5/自然涨停73/竞价182）→ 四源链发布入库
  （raw=365/partitions=1/runs=1）→ 重跑 `run_strategy_daily_flow --date 20260818`
  三线转正式（9 步全 ✅，独立验收通过）。预览 vs 正式对拍：
  preview 列 1→0 全覆盖（三线各 77 行）；池子 ±1（仅预览 603221.SH/605179.SH、
  仅正式 600165.SH，替代池=limit_list_d vs 完整池=kpl，已登记 row_missing 类）；
  seal_med 12 行 0.075919→0.076754（sentiment 不变，中）；信号级预览 a1=2
  （000735.SZ、600598.SH）→ 正式 a1=1（000735.SZ）——600598.SH 因完整口径
  broken_count 25 / broken_rate 0.238095（预览替代低估 23 / 0.22549）被 a1
  门禁否决，**未预填 trades，预览否决按设计生效**；trades 仅预填 000735.SZ
  （T+1=20260819）。
### 替代口径信号差异定位：a1 全为 row_missing、m6 为概念层 theme_leader 翻转（2026-08-19）

- diag v3 规则搜索（含组合规则）：**组合(count>S且last_gap<=N)排除在 2 月/8 月
  两窗口均为最优**——N=3 时 93.86% / 95.17%（漏排=0，过排 17/42 vs 现规则 57/227）。
  但 000533.SZ（0804，2连板但近 13 日 6 板）与 605179.SH（0812，3连板 8/12）
  属“真连板但近 13 日多次涨停”，组合规则仍会误排——故新增
  `--ntm-protect-streak`（连板数>=2 跳过 N天M板 排除，覆盖此类）。
- crossval 短窗口带 `--concept-has-u-dp`：a1 仍 94.12%（48/51），差异明细确认
  **a1 三个差异全部为 row_missing**（000533 0803/0804、605179 0812，均为 orig
  干净 eligible 信号被 N天M板 规则误排）；m6 0/2 为 **sub 多出假信号**
  （603162.SH 0810、002859.SZ 0811，orig theme_leader=False → sub=True，
  概念层问题）。concept 差异 56→54（dp 补齐仅小幅改善——待
  diag_concept_hasu_sources 定位 has_u 集合是否仍有差）。
- 修复：substitute_event_frame 补齐行的 existing 过滤改为“仅本补齐日已有 ll 行”
  （昨日 ll 行不再挡今日 kpl-only 股）；`--ntm-protect-streak` 落地；
  新增 `scripts/diag_concept_hasu_sources.py`（单日秒级：orig vs sub has_u
  对称差分 + 概念层 u_member_count 差异，定位 theme_leader 翻转）。
- 待执行：带 `--ntm-gap-max 3 --ntm-protect-streak --concept-has-u-dp` 重跑
  短窗口（预期 a1 补回 000533/605179）；diag_concept_hasu_sources 对
  20260804/20260810/20260811 定位概念层差异根源。
### 替代口径短窗口复核 + 两处残余差异修复开关（2026-08-19）

- diag 升级版复核（v2 输出，20250203-0507 / 20260803-0814 两窗口）：忠实替代连板数
  （daily_price.limit_times 优先）对 orig 可解析行 100% 一致（195/195、553/553）；
  orig=None 行（N天M板）100% 复现（漏排 n=0）；但 N天M板 的“近 13 日次数>连板”规则
  过度排除——sub=None 58/24（2 月窗口）、229/87（8 月窗口），即大量 kpl 判为
  首板/2连板/3连板（间隔较久再涨停）的行被替代口径误排除。
- 对拍短窗口（20260803-0814，a1,m6，61s）：行级一致率 85.21%（concept=56、
  row_missing=58）；a1 信号级 48/51=94.12%（差 0.88pp 未过 ≥95% 门禁），m6 0/2
  （样本太少）。row_missing=58 全部为 N天M板 过度排除；concept=56 为 kpl-only
  股票在概念层 has_u 的差异（替代口径缺这些股票）；日级 seal_med 差异 5 天
  （eligible 池变化导致中位阈值偏移）。
- crossval 新增两个修复开关（默认关闭、行为不变，离线 22 项测试通过）：
  - `--ntm-gap-max N`：N天M板 排除改为**组合规则**——排除 ⇔ 近 13 日涨停次数
    > 连板数 且 last_gap（最近一次非当日涨停距今）≤ N；真连板（次数==连板数）
    永不误排、“间隔较久再涨停的首板”（last_gap>N）救回。取代仅“13 日次数>连板”
    （后者对间隔较久再涨停过度排除）。
  - `--concept-has-u-dp`：概念层 has_u 以日线 is_limit（close>=up_limit-0.01）
    全市场补齐，复现 kpl-only 股票对题材扩散/领涨/热度的影响；补齐行 status
    取替代连板数（N天M板 → 空，与冻结口径 board_streak=None 一致）。
- diag v3 结论：has_u 三源覆盖 **kpl 有但 dp 无 = 0**（两窗口，dp is_limit 数量
  与 kpl U 完全相等 277/277、869/869）→ 概念层 dp 补齐为精确复现；N天M板 无
  单一干净规则（现规则 2月 79.42%/8月 73.88%，gap≤3 独立规则 8月 80.32% 但
  会误排真连板），故采用组合规则；diag 规则搜索已加“组合(count>S且gap≤N)”
  评估行。
- 待执行：带 `--concept-has-u-dp`（及组合规则 N 候选）重跑短窗口验证 a1/m6 ≥95%，
  达标后跑全窗口拍板接入 run_daily。
### 对拍诊断：连板来源确认 + 替代口径升级为忠实版（N天M板 排除）（2026-08-19）

- 诊断（diag_kpl_streak_sources）：kpl status 连板数与三个候选来源一致率——
  ll_limit_times 99.13%~100%（000972.SZ 出现过 2连板 vs 1 的差一）；
  daily_price.limit_times 99.74%~100%（仅 10 连板等超长连板重置为 1，
  不影响候选区间 ≤4）；ll_up_stat 因 N/M 多为 N≠M 几乎不可用。
- orig 解析 None 的行 = kpl status 'N天M板'（3天2板/4天3板/…/13天12板，N≠M
  非连续连板形态，冻结口径不入池）+ 少量空 status；这是对拍 sub 新增 2334 行
  （其中 1078 eligible）的根源。
- 已升级替代口径（crossval_kpl_substitute）：连板数优先级改为
  daily_price.limit_times → ll_limit_times → ll_up_stat(N==M)，并新增
  N天M板 排除——近 13 交易日涨停次数（close>=up_limit-0.01，与日更 is_limit
  同口径）> 连续连板数 → 返回 None 不入池，复现冻结口径对非连续连板的排除；
  窗口 13 为观察到的最大 N。
- 其余差异定位：kpl-only 行 3525（SH/SZ 主板，非北交所）orig 已排除、无信号
  影响，已改分类 kpl_only_row 良性剔除；concept=554 来自 kpl-only 股票在概念层
  has_u 的差异（sub 无法复现，待重跑后看残余信号影响）。
- 待验证：diag 升级版（含忠实替代连板数与 None==None 一致率）短窗口复核 →
  达标后重跑对拍短窗口看信号级一致率。
### 对拍首跑结论：替代口径不一致，定位连板数来源与 row_missing 结构（2026-08-19）

- 全窗口首跑（20250116..20260818，380 对拍日，1309s）：行级一致率 77.7%，七线信号
  级一致率均 <95%（a1 82.9% / m6 69.4%）→ 替代口径暂不可用。
- 差异结构：row_missing=5859（其中 3525=orig 独有 kpl-only 行，orig 已排除、无信号
  影响，属良性，已改分类为 kpl_only_row 不计入一致率；2334=sub 新增行，其中 1078
  行 eligible，会真实改变池与 seal_med——日级 seal_med 差异 319 天的根源）；
  streak=49（示例 000972.SZ：kpl 2连板 vs ll_limit_times=1，疑似 ll_limit_times
  口径为不含今日的连续涨停天数，比 kpl N连板 恒小 1）；concept=554（has_u 集合
  kpl tags vs limit_list_d.limit 差异）。
- 已修：crossval 差异分类增加 kpl_only_row（良性剔除）；diff CSV 增 ll_limit_times/
  kpl_statuses 诊断列；新增 `scripts/diag_kpl_streak_sources.py`（秒级）比对三个
  替代连板来源与 kpl status 的一致率，待确认后用一致率最高的来源（疑似
  daily_price.limit_times，日更管线按 close>=up_limit-0.01 重算、含今日）。
- 8/18（kpl 缺席）替代口径演示：pool=79 eligible=14 a1=2（000735.SZ/600598.SH）
  a4=2，其余 0——结论未达标前仅作演示，不作前向。
### kpl_list 缺席替代口径对拍验证脚本（2026-08-19）

- 背景：kpl_list（四源最后一道闸）多次 T 日晚缺席、次日早补发，导致 T 收盘后
  无法产出当日策略；用户要求验证替代口径——T 晚仅用 limit_list_d +
  daily_price + kpl_concept_cons + 指数 + moneyflow 能否产出与完整口径一致的信号。
- 代码核对结论（静态）：事件分类 U/D/Z 权威源本就是 limit_list_d.limit；封单强/
  首封早/成交额/一字板/大盘/概念成员数与 kpl_list 无关；kpl_list.theme 不进判定。
  真实差异点 3 类：① 连板数（kpl status N连板/首板 vs ll_limit_times，
  3天2板 等非连续连板边缘分歧）；② source_gap（kpl 缺席=数据缺口硬排除，
  替代口径需降级为设计内）；③ event_conflict 等交叉审计字段归零。
- 落地：`scripts/crossval_kpl_substitute.py`（只读 0 写库）历史窗口双口径
  逐日对拍七线信号（a1/a2/a3/a4/b1/bc1/m6），输出行级/信号级一致率 + 差异分类
  + kpl 缺席日替代口径演示；门禁=信号级一致率≥95%（--min-signal-consistency）。
- 校验：`tests/test_crossval_kpl_substitute.py` 15 项离线测试通过；
  全量 953 通过 / 4 跳过。
- 未拍板项：对拍结果达标前，kpl 缺席日仍按缺则停（不绕过红线）；达标后
  再决定是否把替代口径接进 run_daily（当日预案可用）。
### 20260817 kpl_concept_cons 按源端最终数据闭合（2594/39 概念，降级标注）（2026-08-19）

- 证据：8/18 00:16 起 4 次 dry-run 的 `20260817.csv.gz` SHA 完全一致
  （`3a369853...`），源端 36h+ 未再补发；同日 kpl_list 完整（409 行）、8/18
  题材成分完整（13,395/5 页）→ 判定 8/17 为源端单日停更，2,594 行（39 概念）
  即最终数据。
- 决策（用户拍板方案 A）：发布 2,594（收据
  `reports/kpl_concept_cons_publication_stock_db_5163f492ff5b_20260819_001001.json`，
  raw=2594），重跑 20260817 三线（幂等），8/17 正式闭合。
- 降级标注：8/17 题材覆盖 39/248 概念；a1 结构线（封强×扩散≥3×早封）保留——
  扩散在已覆盖概念内真实计算，主要风险是漏报而非误报；a2/a3/a4/BC1 题材项
  （题材领涨/B_SHARE）按降级数据计，**不可信**。
- 成交留档：A线 3 笔 + BC1 1 笔信号 T+1 全部 **未成交**（filled=0，预案 09:32
  生成已过 9:25 竞价），`exited` 已回填 T+1 开盘记录，**不产生前向成交样本**。
- 若源端日后补发完整版：按回滚 → 重发 → 重跑流程升级（幂等）。

## 2026-08-18
### 方案 B：run_daily 无日期自动推断最近已收盘交易日（2026-08-18）

- 背景：`run_daily.py` 此前必须显式传 `<T>`，留空则跳过四源链（无 T 不知拉哪
  天）；kpl_list 连续两天深夜才出数据（8/17 约 00:26、8/18 至 23:38 仍未出），
  手动盯时间点易漏，用户希望定时任务零参数闭环。
- 落地：`run_daily.py` 新增 `resolve_target_date()`——显式日期校验后直返；留空
  时经 `runtime.latest_open_trade_date()`（Tushare 交易日历，已含 16:00 前后
  边界）自动推断最近已收盘交易日，四源链与三线策略使用同一日期；推断失败明确
  提示并退出（要求显式传日期），不再静默跳过四源。
- 校验：新增 `tests/test_run_daily.py` 4 项离线测试（显式直返/非法格式/工厂注入
  推断/推断失败传播）全部通过。
- 文档：`docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.1、`docs/M6_DAILY_CHECKLIST.md`
  §2 同步零参数用法。

### 20260817 kpl_concept_cons 回滚重发核查——源端仍不完整，挂起不发布（2026-08-18）

- 背景：8/17 20:08 dry-run 抓到 775 行并已发布；8/18 晨源端同日期返回 2594 行，
  按发布手册回滚重发。
- 执行：775 行发布已回滚（收据
  `reports/kpl_concept_cons_rollback_stock_db_c67ac79f1c94_20260818_001643.json`，
  库内 20260817 恢复 0 行）；8/18 在 main（415f4cd）复 dry-run 仍 2594 行。
- 结论：**不发布，挂起**。基线 8/7–8/14 每日 13,242–13,390 行、固定 5 页/5 次
  请求；20260817 现 2594 行、1 页/1 次请求 → 源端只吐第一页，题材成分未补齐
  （同日期 kpl_list 五标签全空，两端点同缺）。发布 2594 会固化 5 倍不完整分区，
  即刚回滚的问题；该日本就 data_gap（三线缺则停），无发布收益。
- 状态：20260817 kpl_concept_cons 记为源端未补齐；待源端补发至 ~13k/5 页后
  在新提交上回发（幂等，发布前核对行数）；三线 daily_log 备注已同步。
- 补充（2026-08-18 09:25）：**kpl_list 20260817 已补发并发布**（dry-run 409 行
  ≈ 基线 8/7–8/14 的 306–446 行/日；发布收据
  `reports/kpl_list_publication_stock_db_08d774bb0062_20260818_092521.json`，
  raw=409/partitions=1/runs=1）。本地核验 kpl_concept_cons 8/17 分区内容：
  仅覆盖 39 个概念（2,594 行）vs 基线 8/14 的 248 个概念（13,390 行）→
  源端分阶段发布未完成，挂起判定不变。

### 四源缺口应急写入日常流程 + 20260817 kpl_list 缺日事件登记（待复核）

- `docs/S2_6_RUN_DAILY_RUNBOOK.md` 新增 §2.2.1 四源缺口应急：每晚 22:30–23:00
  跑 `run_daily.py <T>`；kpl_list 缺日当晚 ≤3 次重试 → 次日 9:25 前再跑一次
  （幂等）→ 仍空则 `data_gap` 登记（m6/s26/s27 daily_log notes +
  CHANGELOG/PROJECT_STATUS 留档），当日三线策略缺则停、不产伪信号、不绕过红线。
- `docs/M6_DAILY_CHECKLIST.md`：§1 更新为 run_daily 自动补四源（22:30 后，
  kpl_list 最晚）；新增 §1.1 四源缺口应急；§10 补救表补缺日处理。
- 新增只读诊断工具 `scripts/probe_kpl_list_gap.py`：独立校验某交易日 kpl_list
  是否真的缺数据（五标签/同族接口/交易日历/库内最新日期）。
- 事件：**20260817 kpl_list 缺日——已闭合（data_gap 登记）**。5 次尝试全空
  （20:08/20:13/20:17/23:20/23:35，均为红线拒绝）；8/18 晨 `probe_kpl_list_gap.py`
  复探测：交易日 ✓、kpl_list 五标签全空、但同族 kpl_concept_cons=2594 /
  kpl_concept=219 有数据 → 判定为 kpl_list 单端点源端缺供（非整体缺日）。
  三线 daily_log（m6/s26/s27）已登记 20260817 行（data_gap）；当日策略按设计
  停止、不产伪信号。若源端后续补发，可随时回填补跑（幂等）。
- **附带发现：20260817 kpl_concept_cons 发布可能不完整**——8/17 20:08 dry-run
  抓到 775 行并已发布，8/18 晨源端同日期返回 2594 行（源端分阶段补齐）。当日
  策略已停、不影响决策；但提醒：同日晚间抓取题材成分可能不全，今晚 20260818
  流程建议跑完后次日晨复核行数，若增长按发布手册回滚重发。

## 2026-08-17
### 四源发布链并入 run_daily（每晚一键闭环）（2026-08-17）

- 背景：每晚补齐四源（limit_list_d/kpl_list/kpl_concept_cons/stk_auction）
  需手跑 4×4 条命令；kpl_list 源端约 22:30 才出当天数据，是当晚最后一道闸。
- 落地：新增 `scripts/daily_four_sources.py`——单源四步链
  （dry-run → prepare → backup → publish），行数自动取自发布计划 JSON 的
  `raw_rows`（publish 侧仍与计划/暂存表逐项勾稽）；幂等（当日已发布则跳过）；
  单源失败不阻断其余源与数据流水线；dry-run 沿用干净工作树红线（同 HEAD 目录
  自动 `--resume`；旧提交目录不冲突、仅提示可清理——修复 8/17 晚
  提交 b8839d8 后旧目录被误判 stale 阻塞 kpl_list 重试的问题）。
- `run_daily.py` 改为 argparse：`run_daily.py <T>` 顺序执行 四源发布链 →
  数据入库 + 复盘 Excel → 三线策略（M6+A线+BC1）→ `fill_s2_6_trades.py`
  回填（幂等）；`--skip-four-sources` / `--database` 可选。
- 校验：`tests/test_daily_four_sources.py` 17 项离线测试（注册表/脚本名/参数
  构造/目录命名/计划行数/按 mtime 阈值选最新产物/链式 ok、skipped、dry-run
  失败分支）；全量离线 933 项通过（4 跳过）。
- 文档：`docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.1/§2.2、`docs/M6_RUN_DAILY_RUNBOOK.md`
  §3、`docs/TECHNICAL_INDEX.md` 同步；工作流提示：跑 `run_daily.py <T>` 前先
  commit 当日已跟踪产物（干净工作树）。

### S2-7 BC1 新线立项 + 工具/记账模板（2026-08-17）

- 背景：三条研究线组合确认，按建议顺序立项 S2-7 BC1 = A1 × B_SHARE × C_LG_NEG；
  并行探索新线，不改 M6 v2 / S2-6 A线。
- 样本内预检（`bc_combo_precheck.py`，只读 0 写库）：推荐 A1+B_SHARE+C_LG_NEG
  n=467 +2.57%/PF 9.95/盈亏比 3.44/回撤 −7.0%；简版 A1+B_SHARE n=635
  +2.50%/PF 10.01/回撤 −7.0%（仅样本内结构，非前向承诺）。
- 冻结阈值：B_SHARE=领涨题材 `u_market_share` 日变化 ≥0.0161（全候选 median）；
  C_LG_NEG=`lg_imb=(buy_lg−sell_lg)/(buy_lg+sell_lg)≤0`；A1 复用 S2-6 判定线。
- 落地：`scripts/s2_7_daily_signal.py`（只读，复用 M6 冻结语义复刻 +
  `s2_6_daily_signal.add_a_line_markers`，新增 `concept_share_delta_map` /
  `load_lg_imbalance` / `add_bc1_markers` / `apply_selection_bc1`）;
  `scripts/s27_common.py`（信号 CSV 装载 / `bc1_signal_mask`）;
  `scripts/fill_s2_7_trades.py`（从库预填/回填 `s27/trades.csv`，net 扣 20bp，
  人工列仅填空保留，同步回填 daily_log）。
- 模板/记录：`templates/s27_trades.csv` / `templates/s27_daily_log.csv` /
  `templates/s27_equity.csv`；`s27/` 首份空记录（daily_log/trades/equity）。
- 修复：`load_lg_imbalance` 原公式缺括号（`buy − sell/denom`）改为
  `(buy − sell) / denom`，并加回归测试。
- 校验：`tests/test_s2_7_daily_signal.py` 8 项、
  `tests/test_fill_s2_7_trades.py` 13 项离线测试全部通过。
- `.gitignore`：新增 `s27/signals/`、`s27/plans/`（与 m6/s26 一致）。
- 文档：新增 `docs/S2_7_FORWARD_DESIGN.md`；同步 `docs/STRATEGY_LINES.md`、
  `PROJECT_STATUS.md`、`docs/TECHNICAL_INDEX.md`。
- 首次真实跑批（2026-08-17）：用户在终端执行
  `venv/bin/python scripts/s2_7_daily_signal.py --database stock_db --date 20260814`
  → pool=61 / eligible=14 / a1=1 / bc1=0 / signals=0；唯一 A1 为
  601609.SH 金田股份（B_SHARE=0.03125≥0.0161 通过，lg_imb=+0.0245>0
  被 C_LG_NEG 真实过滤）；`transaction_read_only=on`、数据库写入 0 行。
- 补丁：`fill_s2_7_trades` 空信号日回填 `fillable/filled/exited=0` 并在
  daily_log 记 `无 bc1 信号` 备注（避免无信号日人工列留空）；新增对应回归
  测试，`tests/test_fill_s2_7_trades.py` 由 12 项增至 13 项。

### S2-7 每日编排 + 三线 Excel 合并（2026-08-17）

- 背景：用户希望 `run_daily.py` 一条命令跑完 M6 / S2-6 A线 / S2-7 BC1 三线，
  并把三线明日策略输出到同一个 Excel。
- 落地：新增 `scripts/run_s2_7_daily.py`（BC1 明日策略 + 9:25 预案 + 速览卡 +
  trades 预登记，复用 M6 新鲜度/日历基础设施）；新增
  `scripts/verify_s2_7_daily_signal.py`（BC1 契约/哈希/语义 + 数据库重算
  独立验收）。
- 合并升级：`scripts/merge_strategy_excels.py` 由双线扩为三线，输出
  `reports/复盘_<T>_专业版_明日策略_三线.xlsx`——总览 → M6 两 sheet →
  A线 两 sheet → BC1 两 sheet → 其余复盘 sheet，每 sheet A3 加策略线标注；
  单线文件与原复盘不覆盖、幂等。
- 一键流程升级：`scripts/run_strategy_daily_flow.py` 串 M6 → A线 → BC1 →
  三线合并，`run_daily.py` 末尾任务描述改为 `M6+A线+BC1 明日策略（三线 Excel）`
  （allow_fail）。
- 校验：`tests/test_run_s2_7_daily.py`（5 项）、
  `tests/test_verify_s2_7_daily_signal.py`（3 项）新增；
  `tests/test_merge_strategy_excels.py` 改三线 6 项、
  `tests/test_run_strategy_daily_flow.py` 改三线 5 项；相关 39 项离线测试通过。
- 文档：新增 `docs/S2_7_RUN_DAILY_RUNBOOK.md`；同步 `docs/STRATEGY_LINES.md`、
  `PROJECT_STATUS.md`、`docs/TECHNICAL_INDEX.md`。

### A线前向并行记账 V1(2%) 条件退出（2026-08-17）

- 背景：S2 条件退出预检跑批通过探索性判定线（翻倍候选线 V1(2%) Δ+0.51pp/
  回撤 −14.8%/月度 7/10）；用户拍板选 1——A线前向并行记账，不动任何冻结口径。
- 落地：`s26/trades.csv`（含模板）增 5 列 `cond_hold`（T+1 开盘≥up_limit×1.02
  → 1）/`cond_exit_date`（触发=T+2，未触发=T+1）/`cond_exit_price`/
  `cond_gross_return`/`cond_net_return`（net 同扣 20bp）；`fill_s2_6_trades.py`
  T+1 收盘回填 cond_hold、T+2 收盘回填触发笔的卖出价/收益（幂等）；
  `run_s2_6_daily.py` 预案 sheet / 速览卡 / 策略差异对照标注 V1(2%) 分支；
  `s26_common.py` 增 `cond_hold_flag` 纯函数（9:25 可判，与预检同口径）。
- 校验：`tests/test_fill_s2_6_trades.py` 17 项、`tests/test_run_s2_6_daily.py`
  10 项离线测试全部通过。
- 修复（2026-08-17 补跑发现）：`fill_s2_6_trades` 的 `cond_exit_date` 改用
  `resolve_next_trading_day` 日历感知解析 T+2——T+1 当天尚无 T+2 行情数据也能
  写出 `cond_exit_date=T+2`（原 `next_trading_day` 依赖数据存在，T+1 当天判为空）。
- 运行手册增补 `docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.2「四源补齐」：limit_list_d /
  kpl_list / kpl_concept_cons / stk_auction 每日收盘后的 dry-run → prepare →
  backup → publish 四步链路模板（run_daily 不覆盖这四源，缺任一 M6/A线 按设计停止）。
- 记录链：T 收盘预登记 → T+1 9:25 人工 → T+1 收盘回填 cond_hold → T+2 收盘
  回填触发笔 cond 收益；40 日后按基准 vs 条件退出双口径证据决定是否升级。
### S2 条件退出预检（2026-08-17）

- 背景：用户追问"T+1 高开甚至涨停，是否也要 T+1 开盘卖？卖点是否过于死板？"
  退出口径封口（s2_exit_precheck）只否定了**无脑持有**（t2_close Δ+0.83pp 但
  回撤 −52.5% 超限），未回答**条件持有**。
- 落地：`scripts/s2_exit_precheck.py` 的 `simulate_rows` 向后兼容追加 3 个
  9:25 竞价可知的观察字段（`t1_open_pct` 高开幅度 / `t1_at_limit` 开盘即涨停 /
  `t2_open` 条件持有卖出价，U13 对称 adj 同源，`fund_flow_shape_precheck` 复用
  不受影响）；新建 `scripts/s2_cond_exit_precheck.py`（只读 0 写库）对比 8 个
  条件退出变体（V0 基准 / V1 高开≥2/3/5% / V2 开盘即涨停 / V3 并集）× 4 样本线，
  adj 完整子集横比 Δ几何/右尾/回撤 + 翻倍候选线月度一致性，只报告不立项。
- 校验：`tests/test_s2_cond_exit_precheck.py` 11 项离线测试通过（条件分支、
  U13 单侧缺失原始价兜底、多日腿缺失截断、原 7 出口列保留）。
- 跑批结论（2026-08-17，只读 0 写库）：翻倍候选线上 `V1(2%)` 高开≥2%→持有至
  T+2 开盘卖通过探索性判定线（Δ+0.51pp、右尾 40.9%→58.2%、回撤 −14.8%、
  月度 7/10），登记「速翻倍候选条件退出」；base（M6 v2）线全部 V1 变体差于
  V0、M6 v2 冻结口径不动；母样本/L2∪L3 无稳定增益。待用户拍板：A线前向
  并行记账 V1(2%) 或维持封口。
### 策略台账 docs/STRATEGY_LINES.md（2026-08-17）

- 背景：用户将新开对话研究其他可行策略，需要一条"秒继承"路径，避免折返跑。
- 落地：新建 `docs/STRATEGY_LINES.md` 一页台账——现役两条策略（M6 v2 冻结 /
  S2-6 A线 前向）判定线/空仓/买卖点/前向判据、研究线证据结论、硬边界
  （冻结/封口/否定登记）、研究纪律（门禁 e1–e6、前向验证唯一、只读库）、
  每日操作入口。维护规则：任何策略线变化必须同步本页。
- `docs/TECHNICAL_INDEX.md` 已登记。
### 双线合并 + run_daily 接入策略环节（2026-08-16）

- 背景：用户希望 M6 与 A线 两条策略放在同一个 Excel 看，并且 run_daily 跑完
  数据后自动带出两条策略的明日策略。
- 落地：`scripts/merge_strategy_excels.py`（纯文件，不连库）把
  `复盘_<T>_专业版_明日策略.xlsx`（M6）与 `..._A线.xlsx` 合并为
  `复盘_<T>_专业版_明日策略_双线.xlsx`：总览 → M6 两 sheet → A线 两 sheet →
  其余复盘 sheet；每 sheet A3 加策略线标注（M6 v2 冻结慢线 / S2-6 A线速翻倍
  研究线）；M6/A线 单线文件与原复盘均不覆盖；幂等。
- `scripts/run_strategy_daily_flow.py`（只读编排）：run_m6_daily → M6 验收 →
  s2_6_daily_signal → A线 验收 → run_s2_6_daily → 合并双线 Excel 一条命令；
  `--with-run-daily`/`--skip-verify` 可选。
- `run_daily.py` 末尾追加策略环节（allow_fail，失败不阻断数据流水线）：
  生成复盘 Excel 后自动跑双线流程。
- 校验：`tests/test_merge_strategy_excels.py`（5 项）+
  `tests/test_run_strategy_daily_flow.py`（4 项）离线测试通过；
  20260814 真实文件合并冒烟通过（sheet 顺序与标注正确）。
### S2-6 trades 预填 theme_leader 布尔转换修复（2026-08-16）

- 现象：20260814 预登记行 `theme_leader=1`，但信号 CSV 原始值 `'0'`（当日
  a2=0，601609.SH 非题材领涨）。
- 根因：`s26_common.load_a_line_signal_csv` 只转换了
  is_a1..is_b1/one_word/excluded，未转换 `theme_leader`；`prefill_trade_row`
  对非空字符串 `"0"` 判真 → 写成 1。
- 修复：`theme_leader` 加入 `s26_common.BOOL_COLUMNS`（CSV `"0"/"1"` → bool）
  与 `REQUIRED_COLUMNS`；回归测试断言 CSV `"0"` 载入后为 `False`、
  预填行 `theme_leader=0`。全部相关测试 64 项通过。
### S2-6 trades 预填/回填流程落地（2026-08-16，fill_s2_6_trades + 编排接入）

- 背景：S2-6 A 线前向模拟需要与 M6 一致的记录链——T 收盘预登记、9:25 人工
  确认、T+1 收盘后回填竞价/开盘/收益。
- 落地：`scripts/fill_s2_6_trades.py`（只读 0 写库）：读 s26/signals/T_*.csv
  （a1 判定线）→ 从库预填/回填 s26/trades.csv——auction_price=raw_stk_auction
  (T+1)、exit_date/open_price/exit_price=daily_price(T+1) 开盘（T+1 开盘卖
  封口）、gross/net=open(T+1)/up_limit(T)−1（net 扣 20bp）；filled 默认=竞价≤
  挂单价且非一字板；人工列 filled/fill_reason/notes 仅填空保留；同步回填
  s26/daily_log.csv 的 fillable/filled/exited。
- `run_s2_6_daily.py` 编排接入：T 收盘即重建 s26/trades.csv 预登记行
  （exit_date=T+1），与 run_m6_daily 行为一致。
- 模板：`templates/s26_trades.csv` 增加 filled/fill_reason/exit_date/
  gross_return 列（与 M6 同构）。
- `.gitignore`：`s26/signals/`、`s26/plans/` 加入（可复现产物，与 m6 一致；
  s26/daily_log.csv、s26/trades.csv、s26/equity.csv 继续纳入 git 跟踪）。
- 校验：`tests/test_fill_s2_6_trades.py` 12 项离线测试通过（prefill 全部分支 /
  gross-net 公式 / merge 保留人工列 / a1 聚合 / daily_log 回填）；
  既有 run_s2_6_daily 10 项保持通过；共享纯函数抽到 `scripts/s26_common.py`
  消除循环导入。
### S2-6 每日编排落地（2026-08-16，run_s2_6_daily）

- 背景：S2-6 A 线进入前向模拟后，需要与 M6 一样的"T 收盘 → 明日策略 +
  9:25 预案"每日编排，并明确标注与 M6 v2 冻结线的策略差异。
- 落地：`scripts/run_s2_6_daily.py`（只读 0 写库，复用 run_m6_daily 的
  数据新鲜度自检 / T+1 解析 / 速览卡写入）：读取 `s26/signals/T_<T>.csv`
  （a1 判定线）→ 复盘 Excel 追加 `🎯明日策略·A线速翻倍` /
  `⏰9：25预案·A线速翻倍` 两 sheet，另存 `复盘_<T>_专业版_明日策略_A线.xlsx`
  （不覆盖原复盘，与 M6 的 `_明日策略.xlsx` 分开）→
  `s26/plans/next_day_<T+1>.md` 速览卡。
- 差异标注：sheet 顶部【策略差异对照】= M6 v2（冻结慢线：up/过热空仓、
  L1 题材领涨×首封早）vs S2-6 A线（速翻倍研究线：a1 全环境交易、
  封单强×扩散≥3×首封早；买卖点与一字板口径相同）；并行记账 a2/a3/a4/b1
  逐日记录。
- 校验：`tests/test_run_s2_6_daily.py` 10 项离线测试通过（CSV 装载 /
  a1 掩码 / 并行计数 / 行构建 / Excel 追加幂等与原文件不覆盖 / 差异标注 /
  速览卡）；20260814 真实信号 + 真实复盘 Excel 离线冒烟通过。
- 运行手册 `docs/S2_6_RUN_DAILY_RUNBOOK.md`。
### S2-6 首次跑批（2026-08-16，20260814 信号 + 独立验收通过，提交待用户执行）

- 信号 20260814（冻结窗口外真实最近交易日）：pool=61 / eligible=14 /
  a1=1 a2=0 a3=0 a4=1 b1=0 / signals=1；sentiment=中 / market_state=up；0 写库。
- 独立验收通过（契约与哈希 / 数据库重算 / 信号语义全过）。
- 修复：验收器哈希复算不一致（float 哈希用 fmt 10 位有效数字 vs CSV 全精度
  字符串）→ 工具改写 fmt 规范化 CSV（单元格==哈希 token）、验收器数值列转
  float + fmt 归一比对；新增 CSV 往返哈希回归测试，离线测试 17 项全过。
### S2-6 前向立项（2026-08-16 工具+验收+模板就绪，提交待用户执行）

- 背景：S2-5 判定 5 条结构线过 e1–e6，A1 为判定线；进入与 M6 并行的前向模拟。
- 落地：`scripts/s2_6_daily_signal.py`（只读 0 写库，复用 m6_daily_signal 冻结
  语义复刻，选择层换 A 线）+ `scripts/verify_s2_6_daily_signal.py`（独立验收）
  + `templates/s26_*.csv` + `docs/S2_6_FORWARD_DESIGN.md`。
- 语义冻结：首封早 ≤111039.0；封单强 = limit_amount_ratio ≥ 当日 eligible 中位；
  情绪 冷≤11/热≥20（20250116..20260728 锚点）；可成交 = eligible ∧ 线 ∧ 非一字板；
  退出 T+1 开盘卖（封口）。判定线 a1 全环境交易（无 M6 v2 空仓），a2/a3/a4/b1
  并行记账对撞环境方向。
- 校验：16 项离线测试通过；冻结候选复算 A1=1152/A2=103/A3=682/A4=531/B1=554，
  与 S2-5 门禁计数（1126/98/665/516/536）差=一字板+状态边界，标记逻辑一致。
### S2-5 带门禁正式预检（2026-08-16 跑批完成，提交待用户执行）

- 背景：S2-3dim 判定"有结构"后，把结构线套回标准门禁 e1–e6；不再预设 M6 v2
  空仓（up 空仓与诊断最优结构方向相反），环境分档登记线对撞。
- 跑批结论（只读 0 写库）：**5 条结构线全过 e1–e6**——A1 强结构 n=1126
  +2.26%/PF 7.88/回撤 −12.4%，A2（×题材领涨）n=98 +2.82%/回撤 −4.8%，
  A3（×情绪热）n=665 +2.43%，A4（×大盘up）n=516 +2.67%/PF 12.32，
  B1（弱市对照）n=536 +1.82%；CTL（L1×早封无封单/扩散）回撤 −34.6% 不过线。
- 登记：环境维度=增强项非必要条件（up/热 > 弱市，但弱市也过线）；封单×扩散
  是回撤控制关键；月度一致性 100% 月正（样本内）。下一步 S2-6 前向立项
  （A1 骨架 + A4/A3 环境条件，复用 M6 前向框架，空仓规则重定）。
## 2026-08-16

### 三维因素结构诊断（S2_3DIM_FACTOR_DIAG，2026-08-16 跑批完成）

- 背景：既有 M6/S2 研究冻结；"速翻倍"赛道第一道研究闸门——放开门禁与空仓过滤，
  在全部 eligible（6085 行）上检验大盘×题材×个股是否有可榨取的结构。
- 跑批结论（只读 0 写库）：**有结构**。封单强/题材扩散≥3/首封早/题材领涨/情绪热
  为跨网格一致正方向；最优格 `up×扩散≥3×封单强` n=938 均值 +2.31% PF 9.06
  回撤 −9.2%；预登记 C1（弱市×扩散≥3×L1早封强）n=538 +1.83% PF 5.52 回撤 −10.8%，
  C2 通过，C3 连板否定（回撤 −49%）。
- 两个待验点写入 S2-5 立项：①"弱市买点好"方向被否定（大盘 up 反而最强），
  环境方向作为待验变量；②与 M6 v2 空仓规则（up 空仓）冲突，需两线对撞验证。

### 买点赛道预检（S2_BUYPOINT_PRECHECK，2026-08-16 脚本就绪待跑批）
### 买点赛道预检结论回填（2026-08-16，跑批完成，买点赛道封口）

- 跑批结论（提交 `f0795c2`，只读 0 写库）：**买点升级假说被否定**——非一字板
  同批 × T+1 收盘卖，T 日涨停排队买（b0）全线碾压 T+1 竞价买（b1）/T+1 开盘买
  （b2）：母样本 b0 +0.73% vs b1 −0.35%/b2 −0.37%；base 线 b0 +1.69% vs
  b1 +0.12%/b2 −0.16%；翻倍候选线 b0 +1.40% vs b1/b2 −0.12%/−0.11%。**T+1 追买
  在该赛道是负期望——T+1 高开即情绪顶点，买入=接盘**。
- 机制检查：竞价价相对开盘价折价 ≈ 0.00%（集合竞价价=开盘价），"竞价低吸"
  不存在；b1≈b2，bid_at_limit≈3%（竞价即涨停，上限口径）；base 月度一致性
  b0 9/13 月正 > b1 6/12 > b2 6/13。
- 登记：**买点赛道封口**，该时点赛道最优组合 = T 日涨停排队买 + T+1 开盘卖
  （M6 v2 口径 A，前向模拟唯一验证路径）；"速翻倍"若继续只能换赛道（离开
  "涨停次日博弈"：竞价低吸非涨停股/首板分歧/题材轮动启动日低位介入另立）。
- 报告层修复：全样本块此前误用带一字板过滤的 apply()，导致"T 日一字板解锁量"
  恒为 0——已改为不过一字板过滤的 v2_skip 子集；冒烟 7 场景仍全过。最终确认
  跑批（提交 `1e49179`）：M6 v2 空仓过滤后 T 日一字板事件合计 32（母样本 20 /
  base 1 / 翻倍候选 2 / L2∪L3 9），纳入后 b1/b2 仍全线为负，结论不变。


- 承接退出口径预检结论（退出维度封口，"速翻倍"杠杆在买点）：用户拍板今天闭环
  「买点赛道预检」——同一批 T 日涨停事件（M6 v2 空仓）上对比 **T+1 9:25 竞价买 /
  T+1 开盘买 vs T 日涨停排队买**（统一 T+1 收盘卖），附 M6 参照（T 日涨停买→T+1
  开盘卖）。
- 新增只读预检 `scripts/s2_buypoint_precheck.py`（0 写库）：竞价价取生产表
  `raw_stk_auction`（20250117–20260806，覆盖候选 T+1）；b0 跨日腿 U13 对称 adj
  （任一侧缺失 → 两侧原始价），b1/b2 为 T+1 同日买卖无需复权；观察列
  `bid_at_limit`（竞价即涨停，买不进风险）、竞价价相对开盘价折价、T+1 一字板
  占比；4 样本线（母样本/base/L1+首封早+反转30%/L2∪L3）+ base 线月度一致性 +
  全样本（含 T 日一字板事件）b1/b2 解锁量。
- 离线冒烟 7 场景全过（b0 复权/一字板、b1 竞价同日、b2 开盘同日、CA 跳过、竞价
  缺失跳过、bid_at_limit 标记、U13 原始价兜底）。
- 设计 + 登记簿：`docs/S2_BUYPOINT_PRECHECK.md`。待跑批回填结论：b1/b2 在 base
  线上几何 ≥ b0_close 且回撤不炸（Δ≥+0.3pp、回撤≤max(b0+5pp,−30%)、月度正
  ≥2/3）→ 登记"买点升级候选"（M6 前向按竞价价记账）；否则封口登记。


### S2-4 前置：退出口径预检（S2_EXIT_PRECHECK，2026-08-16 脚本就绪待跑批）
### S2-4 前置：退出口径预检 U13 修复（2026-08-16，首次跑批数据被污染后修复）
### S2-4 前置：退出口径预检 U13 修复·第二轮（2026-08-16，"T 有效/T+1 缺失"分支仍是单侧兜底）
### S2-4 前置：退出口径预检结论回填（2026-08-16，第三轮跑批数据干净，维度封口）

- 第三轮跑批 t1_open 与 S2-3 预检逐位一致（母样本 2687 笔 +0.91%/+0.95%/
  −62.4%；翻倍候选线 505 笔 +1.31%/+1.35%/−20.4%），U13 污染彻底清除。
- **结论：退出口径维度封口，不立项 S2-4。**"让利润奔跑"首选 trail10 被否定
  （母样本/base/L2∪L3 全部差于 t1_open，翻倍候选线上仅 Δ+0.32pp）；唯一有量级
  增益是翻倍候选线上的 t2_close（adj 完整子集 n=172，几何 +2.28% vs 同集
  t1_open +1.45%，Δ+0.83pp，右尾改善），但等权回撤 −52.5% 远超放宽上限
  （−20%~−30%）、月度一致性未验证 → 按预登记判定不通过。
- base（M6 v2）线全部变体不敌 t1_open（落袋为安成立，不改判定线）；L2∪L3
  任何退出救不回（连板否定登记复确认）。
- 登记：**T+1 开盘卖是 S2 打板时点下最优退出**；"速翻倍"继续的方向是换买点/
  换赛道，不在退出上做文章。若用户拍板放宽回撤，可另立 S2-4 探索引擎
  （t2_close，前置月度一致性+回撤归因+M6 前向）。


- 第二轮跑批后核对：`base` 行与 S2-3 预检逐位一致（73 笔 +1.70%/回撤 −6.3%），
  但母样本/L1 行 t1_open 均值/回撤仍与 S2-3 预检严重不符（母样本算术 +0.44% vs
  +0.95%，回撤 −1341% vs −62%）。
- 根因：第一轮修复只处理了"T 侧缺失"分支；**"T 有效、T+1 缺失"分支仍把
  buy_basis 用 T 的真实 adj、卖价用原始价** → 单侧兜底（净收益被真实累积因子
  放大/缩小），污染集中在 adj 不完整的小盘行。
- 修复：k==1 腿按 `pair_valid = T 有效 and 当日有效` 统一决策——任一侧缺失 →
  **两侧都置 1.0（原始价）**，仅两侧都有效才用真实前复权因子；冒烟新增场景 G
  （T adj=2.0、T+1 缺失 → t1_open 必须 = 原始价 +4.8% 而非 −47.5%）并全过。
- 报告层升级：每条线先给"全样本 t1_open（M6 v2 参照）"，再给 **adj 完整子集**
  （T+1..T+5 全程有效 adj，7 出口同一行集直接横比）+ **Δ 几何（相对同集
  t1_open）** + Δ 矩阵——消除"多日腿只覆盖 adj 完整行"的样本混杂（此前 t2_close
  的 n≈993 vs t1_open n≈2687，不可直接比）。
- 前两轮跑批结论全部作废，需用修复后脚本重跑回填。


- 首次跑批结果可疑：母样本/L1/L2∪L3 算术均值异常高（+4.3%~+6.9%）、等权回撤
  −2600%~−4900%，与 S2-3 预检同线（L1+首封早+反转30% 算术 +1.36%）严重不符；
  base 行（73 笔 +1.70%）干净 → 污染集中在小盘/adj 缺失行。
- 根因：`simulate_rows` 复制了 v1-v3 的**单侧 adj 兜底**语义（`_adj` 只把缺失侧
  置 1.0，另一侧保留真实累积因子）——正是 U13 红线禁止的行为（2026-07-27 曾
  单日虚增 +1666% 假收益）。
- 修复（与 `walk_forward_s2._adj_pair` 对齐）：1 天腿任一侧 `adj_factor` 缺失/非正
  → **两侧都按原始价**（价格连续性已通过，原始价即真实收益）；多日腿（T+2 起）
  要求 T..当日全程有效 adj，否则截断该行多日腿；新增数据质量行
  `adj_symmetric_raw` / `hold_adj_incomplete`。离线冒烟扩到 6 场景，并当场抓出
  "1 天腿单侧兜底"残留并修复，全部通过。
- 首次跑批结论作废，需用修复后脚本重跑回填。


- 用户拍板：M6 v2"慢而稳守住本金"已固化；并行开发"速翻倍"策略（S2-4）。
  翻倍口径放宽回撤上限（接受 −20%~−30%，不要求 e4），重点看几何增长/盈亏比/
  右尾捕获——退出必须"让利润奔跑"，T+1 开盘卖天然砍断右尾。
- 新增只读预检 `scripts/s2_exit_precheck.py`（0 写库）：同一批 S2 打板时点样本
  （T 日 up_limit 买 20bp、一字板不可买、CA 跳过、对称 adj、M6 v2 空仓）上对比
  7 个退出口径：`t1_open`（基准）/`t1_close`/`t2_close`/`t5_close`/
  `break_next_open`（断板次日开盘，上限 T+5）/`trail10`（最高收盘回撤 10%，
  上限 T+5）/`half_split`（T+1 半仓+剩余断板次日开盘）；4 条样本线（母样本 /
  base M6 v2 / L1+首封早+反转30% 翻倍候选 / L2∪L3 连板否定参照）。
- 翻倍口径统计：单笔几何/算术/右尾捕获（前10%盈利占比）/胜率/盈亏比/等权回撤；
  每线几何最优 + 退出×样本几何矩阵。行情取到 20260814 保证 T+5 持有期充足。
- 离线冒烟 5 场景全过（连板→断板→震荡、trail 触发、前复权 adj、CA 跳过、
  T+5 上限断板），逐口径核对净收益数学。
- 设计 + 登记簿：`docs/S2_EXIT_PRECHECK.md`。待用户跑批回填结论：某退出变体
  几何显著高于 t1_open 且右尾改善 → 立 S2-4 正式引擎候选；否则速翻倍赛道封口。

### M6 半自动进度汇报工具（2026-08-16）

- 新增 `scripts/m6_progress_report.py`（只读本地文件，0 写库、不连库）：
  读 `m6/daily_log.csv` + `m6/trades.csv` + `m6/signals/T_*.csv`，一条命令输出
  CHECKLIST §6 汇报口径——回放交易日 / 日历自然月 / 信号数（main/sel_f4）/
  可成交与已退出笔数 / main 前向指标（mean/PF/盈亏比/回撤）/ 判据进度（e1–e6
  与还差多少）/ g6 偏差预检（成交率、开盘 vs 挂单价偏差）/ 低位弱势观察标记
  统计；配套 4 项离线测试。
- 当前真实前向样本（0715–0814，6 个回放交易日）：信号 5、可成交 3、已退出
  3 笔全负（均值 −2.54%，PF 0，回撤 −7.6%）——样本极小不判方向；成交率 60%
  触发 g6 预检（利欧/方正科技一字未成交），符合预案"不追价"纪律。

### M6 工具：低位弱势首板观察标记（2026-08-16）

- S2 位置预检结论落地到前向记录：`scripts/m6_daily_signal.py` 信号 CSV 新增
  full 契约观察列 `price_pct_60` / `gain_5d` / `low_pos_weak`（T-1 收盘前复权，
  `low_pos_weak = price_pct_60<=1/3`，S2 预检最差档）；**仅观察不参与判定**。
- 验证器兼容双契约：legacy 旧 CSV（0715/0716/0728/0803/0807/0814）按旧列集
  复算哈希继续可验；full 新 CSV 增加 position 列重算比对 + `low_pos_weak`
  语义检查。离线测试 25→28 项全过。
- 目的：M6 前向（20260817 起）逐日积累"低位弱势首板"真实样本，验证该子集
  是否持续偏弱（不改判定线）。
- 修复：验证器对 `price_pct_60`/`gain_5d` 重算比对改容差（CSV 10 位有效数字
  落盘与 DB 重算存在最后一位精度差），`rtol=1e-6/atol=1e-9`，仅观察列不受
  判定语义影响。

### S2-5 候选：位置形态预检（S2_POSITION_PRECHECK，2026-08-16 跑批完成）

- 用户质疑"打板买点=涨停价=近几日最高，买入就开始跌（高位站岗）"，抽查
  福日电子 20260716（net −2.55%）。新增只读预检 `scripts/s2_position_precheck.py`
  （提交 `bea874d`）：T-1 收盘可观测 7 个位置特征（距前60/120日高、前5/20日
  涨幅、近60日价格分位、MA20/60 乖离），M6 v2 口径三分位 + 盈利/亏损分离 +
  叠加门禁。
- **结论：用户直觉被否定——高位强势首板更好，低位弱势（超跌反弹）首板最差**。
  base 上 `price_pct_60` 高 档 25 笔 +2.43%/胜率 80%/PF 7.94 vs 低 档 +0.50%/
  胜率 33.3%；福日电子实为低位超跌反弹（price_pct_60=0.000、前5日 −14.9%、
  MA60 乖离 −12.9%），恰落最差档。
- **全部 21 条叠加线未过 e5（样本 24–25 < 30）→ 不立项 S2-5、不改 M6 v2 判定线**；
  位置形态维度封口（高位>低位登记），M6 前向（20260817 起）为唯一验证路径。
- 登记簿：`docs/S2_POSITION_PRECHECK.md` §5。

### S2-3：选择层升级 dry-run 引擎（Q2 换手高稳健线，正式门禁立项）

- 选择层预检定稿（`scripts/s2_selection_precheck.py`，只读诊断，366 交易日，
  非空仓窗口 174 日）：8 个 A 级特征 + 反转/量比/换手/炸板率/晋级率逐线叠加
  门禁判定。**M6 v2 base 复现 73 笔 +1.70%/PF 4.78/e1–e6 全过**；Q2 换手高为
  唯一稳健正向特征且梯度全单调（前40% +1.94%/PF 5.38/回撤 −3.1%；前30% +2.23%/
  PF 8.34 但样本不足 e5 ❌）；反转 R1/R2、量比 Q1、炸板率 W1、晋级率 W2 在 base
  上全部加不上去（W1/W2 完全退化 73=73），组合叠加更差 → 否定登记。
- 翻倍口径候选登记：`L1+首封早+反转30%`（504 笔 +1.36%/PF 3.42/回撤 −20.4%）
  与 `L2∪L3` 连板全（几何 +0.55%、回撤 −51.6%，连板赛道否定）→ 留 S2-4
  （多候选容量设计）再探，本次不实现。
- 用户拍板：S2-3 只做 Q2 稳健线（无新数据依赖，冻结候选 CSV 特征直接复算）。
- 新增 S2-3 引擎（7 文件）：`schemas/walk_forward_s2_3.json`（L1 专属契约，5 条线：
  main=q2 判定基线复现 / q2=换手≥当日合格行中位 / q2_top40=前40% 判门禁；
  no_overheat / t1_close_exit 描述线）、`scripts/walk_forward_s2_3.py`、
  `scripts/run_walk_forward_s2_3_dry_run.py`、`scripts/verify_walk_forward_s2_3_dry_run.py`
  及配套测试（离线 27 项全过，冻结 Q2 口径锁死：base=135/q2=66/q2_top40=52）；
  全流程只读、0 写库、不接 run_daily；修复 `79fc3cd`（by_layer 审计键）。
- **S2-3 全区间 dry-run + 独立验收通过**（2026-08-16，报告 `79fc3cd`，manifest
  `ce898199...b5aa29`）：**q2 线 e1–e6 全过**（36 笔 +1.89%/PF 4.73/回撤 −1.8%，
  相对 main 71 笔 +1.65%/PF 4.58/回撤 −2.4% 三向改善，main 与 M6 v2 证据逐笔
  一致）；q2_top40（29 笔 +1.97%/PF 5.30/回撤 −1.4%）e1–e4/e6 全过、仅 e5
  未过（样本 29<30）。**代价：q2 每月约 2 笔（main 约 4 笔），M6 前向观察期
  ~8 个月 → ~15 个月，且属又一样本内选择**；是否升级 M6 判定线待用户拍板
  （推荐 main 维持 + signals_q2 并行记账，证据见
  `docs/WALK_FORWARD_S2_3_EVIDENCE.md`）。

### O3 第二轮：资金反转 × 龙虎榜 离线预判（只读诊断）

- 新增 `scripts/reversal_dragon_precheck.py`（只读，不写库）：A 段=首板资金
  反转确认（控制流通市值/成交额三分位）；B 段=龙虎榜 `top_list.net_buy` →
  次日（实际数据 20251226 起，7.5 个月）。
- **A 级候选（正向）**：主力净流入反向——净流入低/流出首板次日弹性更高，且
  **跨市值/成交额稳健（非小市值效应）**：后20% vs 前20%，小市值 +1.89% vs
  +0.28%、中市值 +1.82% vs +1.05%、大市值 +1.68% vs +1.04%；小成交额档最强
  （+3.10% vs +0.41%）。下一步立项：S2 打板时点线内叠加"净流入反向"过滤，
  走可成交层 e1–e6。
- **否定登记（正向）**：龙虎榜 `net_buy` 对次日无正期望——上榜股 T+1 买 T+2
  卖全部负（前20% −0.51%/PF 0.83）；首板 ∩ 上榜 +0.67% 显著差于全市场首板
  +1.49%（游资爆炒上榜为次日减分项）；综合线（净买入>0 ∩ 净流入≤0）+0.90%
  仍低于全市场首板。
- 证据与登记簿：`docs/REVERSAL_DRAGON_PRECHECK.md`（§5：反转×大盘/情绪交互、
  反转×v2 A 级特征叠加门禁、龙虎榜席位明细、换手量比联合、缺失组定性）。
### O3 第一轮：资金轮动 × 大盘状态 离线预判（只读诊断）

- 新增 `scripts/rotation_momentum_precheck.py`（只读，不写库，不接入
  run_daily）：检验"主力资金 → 板块轮动 → 上涨波段"假设链——T 日题材主力
  净流入排名（`stock_moneyflow` × `tdx_concepts`）对 T+1 板块动量/涨停扩散/
  首板次日收益的预测力；聚合全部下沉 PG 侧 SQL（题材-日 ~38 万行、行业-日
  ~4 万行、首板行 ~2.3 万行），全区间 379 交易日秒级~分钟级完成。
- **结论（A 级 = 0，否定登记）**：① 板块级 Rank IC 次日收益 −0.0203
  （z=−1.96 弱负）、次日涨停家数 −0.1537（z=−11.26 负）；涨停家数正差异
  （Top10 4.3 vs 负流入 0.9）是成分股规模效应（283 vs 52 只），控制规模后
  涨停密度无区分（Top10 1.88% vs 11-20 2.15%）；② 分大盘状态无改善；
  ③ 行业口径同结论；④ 个股级资金确认：净流入前 20% 首板 +0.95%/PF 2.236
  vs 后 20% +1.78%/PF 3.454——**主力净流入为正的首板次日收益更低（接盘/反转
  效应）**；⑤ 组合模拟 Top10 题材首板 +1.45% vs 全市场 +1.49%，资金过滤
  无增益（宽基标签稀释 + 资金无预测力）。
- 证据与未验证方向登记：`docs/ROTATION_MOMENTUM_PRECHECK.md`（§5 登记簿：
  资金流反转确认、龙虎榜 `top_list.net_buy`、多日累计/加速资金流、换手量比、
  大盘×反转联合条件）；M6 v2 结构/情绪特征维持唯一稳健方向，资金流暂作反向
  确认/过滤候选。

### M6 每日编排 run_m6_daily：run_daily 之后一键产出明日策略 + 9:25 预案

- 新增 `scripts/run_m6_daily.py`（只读库，不写生产，不接入 run_daily 正式
  产物链）：数据新鲜度自检（`daily_price`/`index_daily`/四源
  `raw_limit_list_d`/`raw_kpl_list`/`raw_kpl_concept_cons`/`raw_stk_auction`
  均有 T 日数据，缺则停）→ 信号清单 `m6/signals/T_<T>.csv`（与
  `m6_daily_signal` 同源，main 判定线）→ `m6/trades.csv` 全部信号日预登记
  （T 信号行 `exit_date=T+1`，竞价/开盘待 T+1 收盘后自动回填）→ 复盘 Excel
  `reports/复盘_<T>_专业版.xlsx` 追加 `🎯明日策略`/`⏰9：25预案` 两 sheet
  另存为 `复盘_<T>_专业版_明日策略.xlsx`（**不覆盖**原复盘，幂等重跑）→
  `m6/plans/next_day_<T+1>.md` 速览卡（T+1 来源：库下一交易日 / Tushare
  交易日历 / 周历估算回退）。
- **9:25 预案表拍板**（`docs/M6_FORWARD_SIM_DESIGN.md` §3.5）：卖出口径维持
  A（买=理论挂单价 `up_limit(T)`、卖=T+1 开盘），9:25 竞价只作成交率/g6
  校验，不做真实成交路径；分支表（市场 up/过热/无信号 → 空仓；竞价≤挂单价
  且非一字板 → 按挂单价买入；竞价>挂单价 → 不追价；T 日一字板 → 不挂单）已
  写入 Excel 预案 sheet 与速览卡；`fill_m6_trades.prefill_trade_row` 的
  `notes` 自动标注预案提示（如“预案：不追价”）。
- `fill_m6_trades.prefilled_rows_from_signals` 支持 `t1_overrides`
  （T 为库内最新交易日时，T+1 交易日由日历/估算确定，竞价/开盘留待回填）。
- 独立验收器 `scripts/verify_run_m6_daily.py`（库重算核对 Excel/速览卡/
  trades/daily_log + 原复盘未被覆盖 + read-only 声明）；离线单测
  `tests/test_run_m6_daily.py` 9 项 + `test_fill_m6_trades` 预案提示断言
  扩充，M6 相关 50 项离线测试全过。
- **20260814 空仓日冒烟 + 独立验收通过**：market_state=up（近 20 日上证
  累计 ≥2%）、signals=0 → Excel 两 sheet 与速览卡均按“空仓：市场状态 up”
  输出，`daily_log` 记 0 信号，`trades.csv` 无 T 日行（无信号不预登记）；
  数据库写入 0。
- 版本管理：`m6/plans/`（可复现速览卡）随 `m6/signals/` 入 `.gitignore`；
  `m6/trades.csv`/`m6/daily_log.csv` 含人工 9:25 记录仍纳 git 跟踪。
- 运行手册：`docs/M6_RUN_DAILY_RUNBOOK.md`（一键命令、新鲜度自检、9:25
  人工步骤、Excel 融合说明、边界声明）。
- 新增一键流程 `scripts/run_m6_daily_flow.py`：把「复盘 Excel → run_m6_daily
  → 独立验收」串成一条命令（纯编排，不修改任何脚本实现）；`--with-run-daily`
  可自动先跑 `run_daily.py`（生产正式入口，需显式 `--date`），`--skip-verify`
  可跳过验收；离线测试 `tests/test_run_m6_daily_flow.py` 4 项。

### M6 v2 买点日报告补生成 + 月频统计（供用户查看）

- v2 线（L1 题材领涨 + 首封早）全区间（20250116..20260728）月频：**111 个
  信号 / 71 笔可成交 ≈ 月均 6.5 信号、4.2 可成交**；202507/202508/202601
  整月可成交为 0（信号 8/5/9 笔）。近一月（7/17–8/14）v2 买点为 0。
- 补生成两张 v2 买点报告并独立验收通过（DB 写入 0）：
  20260715 跨境通 L1（竞价 3.13≤3.14 成交，T+1 开盘卖 net −0.52%）、
  20260716 福日电子 L1（竞价 11.64≤11.92 成交，net −2.55%）——两笔均属
  “低开档”小亏（2 笔样本，与回测均值 +1.65% 的差异即前向要验证的部分）。
- 20260814 空仓日报告按 v2 复核通过（市场 up、信号 0）。台账
  `m6/daily_log.csv`/`m6/trades.csv` 已含 v2 两笔与 v1 历史三笔。

### 修复：trades 台账重建只增不删（判定线切换不再清空历史行）

- `fill_m6_trades.merge_existing` 原为“全量重建”：换判定线（main_l1_f4）后
  旧 v1 信号行不在重建集合内被清空。已改为“本次重建行重算派生列、人工列仅填空，
  不在集合内的历史行原样保留（只增不删）”，并新增离线测试
  `MergeExistingPreserveTest`（历史行含竞价/成交字段保留）；M6 相关 56 项测试
  全过。
- 库上重验 20260814（v2 判定线）通过，`m6/trades.csv` 三行 v1 历史
  （7/28/8/3/8/7）完整保留。

### M6 判定线 v2：升级为 L1 题材领涨 + 首封早（用户拍板解冻重开）

- **2026-08-16 用户拍板**：M6 判定线由 v1“题材领涨全层（L1 判门禁）”
  升级为 **v2 = L1 题材领涨 ∩ 首封早（F4，ll_first_time<=111039.0）**，
  接受信号频率约减半、观察期更长的代价；证据见 `docs/STRATEGY_ROADMAP.md`
  §7.4（L1+F4：71 笔 +1.65%/PF 4.58/回撤 −2.4%，优于 v1 130 笔 +1.44%/
  PF 3.68/回撤 −8.6%）。
- `scripts/m6_daily_signal.py` 新增选择线 `main_l1_f4`（默认判定线），旧
  `main`（v1）与 `sel_f4`（全层+首封早）保留作并行记账/研究；`run_m6_daily`
  默认 `--selection main_l1_f4`，`verify_run_m6_daily` 同步；`fill_m6_trades`
  新增 `main_l1_f4_signal_mask`；离线测试 55 项全过（新增
  `main_l1_f4` 层/首封早过滤语义用例）。
- 历史记录（7/28/8/3/8/7/8/14）按 v1 生成保留在台账；20260817 起按 v2 跑。
- 文档同步：`docs/M6_FORWARD_SIM_DESIGN.md`（§1 冻结配置）、
  `docs/M6_DAILY_CHECKLIST.md` §0、`docs/M6_RUN_DAILY_RUNBOOK.md`、
  `docs/M6_DAILY_SIGNAL.md`。

### 买点位置 × 卖出口径验证：当前策略全区间不差，更优方向=L1+首封早

- 验证用户观察“买点=涨停价基本是近几日最高点”：77.5% 合格打板突破前 5 日
  新高、买入价平均高于前 5 日最高 +3.6%（成立）。
- 关键发现：盈亏取决于卖出口径——T+1 开盘卖全样本 +1.21%/PF 3.00，止损/
  收盘卖 −0.12%/PF 0.95（高开低走）；M6 冻结的“T+1 开盘卖”方向正确。
- 高位站岗风险：T+1 低开 29.1%、均值 −2.01%；“提前一天买”+11.24% 属
  look-ahead 后视镜，不可落地。
- S2-2 全区间分层对照：L1 题材领涨 130 笔 +1.44%/PF 3.68/回撤 −8.6%（e1–e6
  全过，当前策略全区间并不差）；**L1+首封早（F4）71 笔 +1.65%/PF 4.58/
  回撤仅 −2.4%**（更优方向，样本约减半）；全层合并 167 笔 +1.37%（样本略增、
  质量略降）；4 板 PF 1.13 接近打平。结论已入
  `docs/STRATEGY_ROADMAP.md` §7.4；待拍板：M6 判定线是否调整为
  “L1 题材领涨 + 首封早”。

### M6 20260728/20260803 信号日报表补生成（供用户查看）

- 20260728（市场状态 down、最高板 6、10 只题材领涨）：信号 1 笔（南京熊猫
  L2），T+1 竞价 9.90 ≤ 挂单价 10.35 → 按挂单价买入、成交，T+1 开盘卖
  net −4.55%（`m6/trades.csv` filled=1）。
- 20260803（市场状态 down、12 只题材领涨）：信号 1 笔（利欧股份 L2），
  T+1 竞价 5.28 > 挂单价 5.13 → 不追价、未成交（filled=0）。
- 两张报表 `reports/复盘_<T>_专业版_明日策略.xlsx` 与速览卡均已生成并
  独立验收通过，DB 写入 0；`m6/daily_log.csv` 已同步。

### M6 20260807 不空仓信号日报表补生成（供用户查看）

- 按“不空仓且有信号”挑 20260807（市场状态 range、最高板 4）补跑一键流程：
  信号 1 笔（方正科技 L2，题材领涨），独立验收通过，DB 写入 0；
  报表 `reports/复盘_20260807_专业版_明日策略.xlsx`、速览卡
  `m6/plans/next_day_20260810.md` 就绪。
- 台账记录：T+1 竞价 13.03 > 挂单价 12.87 → 不追价、未成交
  （`m6/trades.csv` 20260807 行 filled=0，`daily_log` 同步）。

### M6 明日策略 Excel 排版与文案优化 + 近一月不空仓日统计

- `run_m6_daily.py` 的 `🎯明日策略`/`⏰9：25预案` 两 sheet 从末尾移到
  「总览」之后（第 2/3 个 sheet）；文案自然语言化并突出重点：新增
  【核心结论】（加粗，直接给出“明日空仓/有 N 笔可操作”结论与原因）、
  【关键数据】【信号清单】/【执行分支】【信号速查】分区；空仓日与信号日
  分别给对应措辞。原复盘 Excel 仍不被覆盖，补跑幂等。
- `verify_run_m6_daily.py` 信号数断言由“前 6 格”放宽为整 sheet 扫描；
  离线测试同步更新（54 项 M6 相关测试全过）。
- 近一个月不空仓日统计（20260716–20260814，22 交易日）：**不空仓 14 日**
  （市场状态 down 10 / range 4）；空仓 8 日（市场状态 up 1 日 + 过热 7 日）；
  不空仓且有信号 5 日、无信号 9 日。

### M6 8/14 正式补跑完成 + 操作清单新增“漏跑/忘跑补救”条款

- **20260814 一键流程正式补跑**（2026-08-16）：`run_m6_daily_flow.py
  --date 20260814`（编排 + 独立验收一条命令）通过，DB 写入 0；signals=0、
  market_state=up（空仓日，最高板 5），`daily_log` 已记录 20260814 行，
  复盘 Excel 追加版/速览卡 `next_day_20260817.md` 就绪，明日（20260817）
  按空仓处理、无挂单操作。
- `docs/M6_DAILY_CHECKLIST.md` 新增 §10“漏跑 / 忘跑补救”：`--date T`
  随时可幂等补跑；分“只漏编排 / run_daily 也没跑 / 四源有缺 / 9:25 人工
  环节漏记”四档给出补救命令与纪律（不调参、不事后挑线、缺口日不计样本、
  竞价缺失不补造记录），并挂接 `LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §11
  整段重发先例。

### limit_list_d 缺口闭合：生产首次回滚 + 整段重发（20260729–20260814）

- **拍板方案①执行**（2026-08-16）：回滚 0814 增量 run `dbc3ffb9`（91 行 raw
  + 1 分区 + 1 运行台账，共 93 行；生产首次回滚，按 runbook 独立权限边界——
  回滚工具绑定计划提交 `224a277`，临时 detached 检出执行后切回 `main`
  `68d83b7`），随后整段 `20260729–20260814` 一次回补 dry-run
  （`reports/limit_list_d_backfill_dry_run_20260729_20260814_68d83b716cd8/`，
  13 日 / 1,547 行 / 40 次请求）并追加重发（run `a5062328`，发布前备份
  `backups/before_limit_list_d_publish_stock_db_20260729_20260814_20260816_091441/`，
  正式发布回执 `reports/limit_list_d_publication_stock_db_a50623282500_20260816_092454.json`）。
- 独立 SQL 17 项只读验收全部通过；最终 `raw_limit_list_d=163505`
  （161,958 + 1,456 + 91）、max=20260814，运行台账仅 `0e99c3c6` 全量 +
  `a5062328` 缺口段两段，`dbc3ffb9` 已清除。
- **M6 窗口外重放复跑**（20260729–20260814）：数据缺口日=0；2 个题材领涨信号
  （20260803 利欧股份 L2、20260807 方正科技 L2）T+1 竞价均高于挂单价 → 默认
  不可买（预案：不追价），main/sel_f4 可成交均 0 笔；证据
  `reports/m6_window_evidence_20260729_20260814_68d83b716cd8_20260816_093603/`
  独立验收通过。
- 证据登记：`docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §11（回滚/重发完整
  证据与结果）、`docs/M6_DAILY_SIGNAL.md` §4（缺口闭合 + 复跑记录）、
  `docs/M6_FORWARD_SIM_DESIGN.md` §7（待办清零）。
- 新增 `docs/M6_DAILY_CHECKLIST.md`（M6 逐日执行件）：冻结配置核对、T 收盘
  四源/run_daily/一键编排+验收、T+1 9:25 人工分支表与记录、T+1 收盘自动回填、
  周末/节假日、10 交易日汇报节奏与判据、每日验收红线、快捷命令与记录文件一览。

## 2026-08-15

### M6 trades 自动预填工具 + 窗口外补充回测（数据缺口登记）

- 新增 `scripts/fill_m6_trades.py`（只读库，不写生产）：主模式从
  `m6/signals/T_*.csv` 信号清单 + 库预填 `m6/trades.csv`——`auction_price`=
  `raw_stk_auction(T+1)` 09:25 竞价价、`exit_date`/`open_price`=
  `daily_price(T+1)`、`gross_return`=`open_price/up_limit(T)−1`（S2-2 可比
  口径）、`net_return`=`gross−20bp`；`filled` 默认 = 竞价 ≤ 挂单价且 T 非一字板，
  人工列（`filled`/`fill_reason`/`notes`）仅填空、保留已有值；`daily_log`
  `fillable`/`filled`/`exited` 回填。试点：20260728 信号 600775.SH（L2，
  记录不判）预填完成（竞价 9.90 ≤ 挂单价 10.35 → 可买，T+1 开 9.90，
  gross −4.3478% / net −4.5478%）。
- `--window START END` 窗口外重放：逐日从库复刻 v2+S2 语义（与
  `m6_daily_signal` 同源）按同一口径回放，输出
  `reports/m6_window_evidence_*/`（`frozen=False` 非冻结补充证据）；
  事件层源缺失日（`limit_list_d` 缺日 → U 事件全 `source_gap`）记为
  `data_gap` 日不崩溃。配套验收器 `scripts/verify_m6_trades_fill.py`
  （独立从库重算：契约列/唯一键/竞价与开盘/退出口径/公式/filled 语义/
  manifest 只读声明），离线单测 16 项全过，trades.csv 与窗口证据资产
  独立验收通过（数据库写入 0）。
- `templates/m6_trades.csv` 增加 `is_sel_f4` 列（M6 设计 §1 并行记账字段）。
- **窗口外回测结论（20260729–20260814，13 交易日）**：12 日
  （20260729–20260813）`raw_limit_list_d` 数据缺口（仅覆盖 20260728 与
  20260814）→ 事件层 kpl 单源、全部 `source_gap`，冻结口径无可合格候选；
  20260814 `market_state=up` 按冻结 `skip=["up"]` 空仓 → 窗口内
  main/sel_f4 两线均无信号、无可交易样本。缺口期本地 dry-run 已预取
  （`reports/limit_list_d_backfill_dry_run_20260729_20260813_78b1ac68abc6/`，
  1,456 行 / 12 日 / 37 次请求，数据库 0 写入），发布待拍板（回滚 0814
  增量后整段追加重发，或扩展发布工具支持缺口插入，见
  `docs/M6_DAILY_SIGNAL.md` §4）；不调参、不改冻结口径。

## 2026-08-15

### M6 判定线拍板：main 判门禁、sel_f4 并行记账

- 冻结线维持 **main × T+1 开盘卖**（用户先前拍板，不引入冻结后变更）；sel_f4
  不冻结为判定线，理由：前向检验重点是成交假设（g6 成交率/9:25 真实竞价价），
  main 样本量约为 sel_f4 两倍（130 vs 71），统计更可靠；sel_f4 的 PF 4.58/
  回撤 −2.4% 来自样本内中位切分，前向外推会压缩，不宜作为唯一判定线。
- `m6/daily_log.csv` 扩展 `signals_sel_f4` 列（main 判定线信号数 + sel_f4
  并行记账信号数），模板 `templates/m6_daily_log.csv`、验收与单测同步；
  20260728（1/1）与 20260814（0/0）两日日志已重生成。
- 设计文档 `docs/M6_FORWARD_SIM_DESIGN.md` §1 与手册
  `docs/M6_DAILY_SIGNAL.md` 写入“main 判门禁、sel_f4 并行记账”：M6 结束时
  main 通过则 sel_f4 作升级候选；main 失败而 sel_f4 记录稳定再单独评审开新版本。

## 2026-08-15

### 四源每日数据管线闭环到 20260814 + M6 选择线工具化

- 增量回填并生产发布三个滞后源（复用既有按区间守卫与无继承增量发布）：
  `kpl_list` 20260729–20260814（5,005 行 / 13 日，run `7e78ead5`）、
  `kpl_concept_cons` 20260807–20260814（80,092 行 / 6 日，run `87ee03c8`）、
  `stk_auction` 20260807–20260814（47,339 行 / 6 日，run `f84f271f`）；
  三者发布 dry-run 均回滚验证，正式 `--apply` 后各自独立 SQL 验收通过。
  至此 `raw_limit_list_d` / `raw_kpl_list` / `raw_kpl_concept_cons` /
  `raw_stk_auction` 四张源表生产最新交易日全部为 20260814。
- M6 信号工具新增选择线参数：`m6_daily_signal.py --selection main|sel_f4`
  （默认 main=冻结线；sel_f4 阈值 111039.0 从 `schemas/walk_forward_s2_1.json`
  冻结中位读取），新增 `is_sel_f4` 列；验收器同步支持
  `verify_m6_daily_signal.py --selection`，M6 相关测试 25 项全过。
- M6 试点首日 20260814（全量数据重跑）：pool=61 / eligible=14 /
  theme_leaders=1 / signals=0（market_state=up 空仓日，符合设计）；
  main 与 sel_f4 两线信号文件与独立验收均通过，`m6/daily_log.csv` 已追加。

## 2026-08-15

### 首个每日增量发布落地（20260814，91 行入生产库）

- 提交 `224a277` 的增量发布链路全流程执行：dry-run（91 行）→ prepare
  （`publication_mode=incremental`）→ 空目标备份 → 发布 dry-run 回滚 → 正式
  `--apply`（raw 91 / 分区 1 / 运行 1，run_id `dbc3ffb9-…`）。
- 独立 SQL 17 项只读验收通过；M6 每日信号 `20260814` 打通（pool=60 /
  market_state=up / signals=0），`m6/daily_log.csv` 追加当日记录。
- 运行手册记录见 `docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §10。

## 2026-08-15

### 发布链路支持每日增量（无继承 schema v5 追加）

- `limit_list_d_publication.py`：`load_verified_run` 接受无继承的完整 schema v5
  运行（要求 `inherited_partition_count=0`、`inherited_rows=0`、逐分区无
  `inherited_from`、summary `inherited=False`）；`target_state` 新增
  `published_max_trade_date`；新增 `require_incremental_append`——增量计划只允许
  追加到已发布最大 `trade_date` 之后。
- `prepare_limit_list_d_publication.py`：自动识别 `publication_mode=incremental`
  并写入计划；backup/publish/rollback 复用既有 run_id/区间约束，仅更新文案。
- 测试新增 4 项（增量运行复验、拒绝携带继承证明、拒绝清单继承计数、尾部追加
  不变量）；limit_list_d 相关 46 项回归全过。
- 运行手册新增 `docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §5 每日增量步骤
  （dry-run → prepare → backup → publish dry-run → --apply → 独立验收 SQL）。

## 2026-08-15

### 回填 dry-run 数据库守卫改为目标区间计数（支持每日增量）

- 提交 `793801d`：`backfill_limit_list_d_dry_run.py` 及三个同构脚本
  （`backfill_kpl_list_dry_run.py` / `backfill_kpl_concept_cons_dry_run.py` /
  `backfill_stk_auction_dry_run.py`）的 `database_state()` 由全表
  `count(*)` 改为按 `trade_date BETWEEN :start_date AND :end_date` 计数；
  生产库已有历史数据时不再误拦单日增量 dry-run，仅拒绝目标区间已存在的重复运行。
- 20260814 单日 dry-run 通过：91 行 / 91 唯一键 / 4 次请求
  （`reports/limit_list_d_backfill_dry_run_20260814_20260814_793801ddeef9`）。
- 60 项离线回归（limit_list_d / kpl_list / kpl_concept_cons / stk_auction 四
  个 backfill 模块）全部通过；`docs/OPERATIONS.md` 同步更新守卫语义。

## 2026-08-15

### M6 每日信号工具落地（只读，从库复刻冻结语义）

- 新增 `scripts/m6_daily_signal.py`（只读单日信号工具，T 收盘 → 次日信号清单）：
  不复用绑定冻结哈希的 v2 构建器，直接从生产库表复刻冻结语义——事件层跑
  `sql/limit_event_normalized_v1_source.sql`（raw_limit_list_d × raw_kpl_list）
  + 冻结 `normalize_record`；概念层读 raw_kpl_concept_cons × raw_kpl_list +
  冻结 `kpl_concept_research` 计算；行情层读 daily_price / stock_basic /
  index_daily（000001.SH 近 20 日 cum20 → market_state，skip=["up"]）。
  输出 `m6/signals/T_YYYYMMDD.csv`（候选池逐行 excluded/theme_leader/overheat/
  market_state_up/is_signal/up_limit/one_word_t_open + row_hash）与
  `m6/daily_log.csv` 当日信号侧记录；数据库写入 0，只读事务。
- 新增 `scripts/verify_m6_daily_signal.py`（独立验收器）：契约/行哈希/业务键、
  信号语义（is_signal == 合格 & 领涨 & 不过热 & 非 up）、数据库重算逐行比对、
  冻结候选交叉核对（--frozen-candidates，窗口内生效）。
- 新增记录表模板 `templates/m6_trades.csv` / `m6_daily_log.csv` / `m6_equity.csv`
  （M6 §4 字段）与运行手册 `docs/M6_DAILY_SIGNAL.md`（每日操作/试点验收/数据质量）。
- 离线测试 19 项新增（模块 10 + 验收器 9）：冻结真值回归——20260728 候选
  `theme_leader` 10/10、`board_streak`/`layer` 全一致，概念日
  u_member_count/u_market_share/market_u_count 与冻结 concept_day 逐值一致；
  组装/过热/市场状态/一字板/行哈希/信号语义单测。
- M6 待办推进：每日信号工具 + 记录表模板已落地，剩余首日试点（最近已发布交易日
  全流程）需库上执行。

## 2026-08-15

### 清扫 S2-2（退出口径升级：T+1 开盘卖主判定线，三线 e1-e6 全过）

- 提交 `5095c78` 落地 S2-2 引擎：`schemas/walk_forward_s2_2.json`（`exit_policy=
  t1_open`，主判定线 T+1 开盘卖无盘中止损；`t1_close_exit` 描述性对照复现原主
  口径）、`scripts/walk_forward_s2_2.py`（`_simulate_s2_account_v2`，仅反置出口
  分支，S2/S2_1 冻结件不改一字）、构建器/验收器 + 26 项离线测试（模块 11 +
  验收器 15），与 S2/S2_1 全量 89 项回归全过。
- 全区间 dry-run（报告 `5095c78`，manifest `8ab9d6a4...1f35`，独立验收通过）：
  L1 可成交 main=130 / sel_f6=69 / sel_f4=71；对照 t1_close_exit=107 与 S2 主
  基线逐值一致（复现验证）。
- **结论：L1 三条门禁线全部 e1–e6 全过**——main +1.44%/PF 3.682/盈亏比 2.455/
  回撤 −8.6%；sel_f6 +1.44%/PF 3.266/盈亏比 2.230/回撤 −7.6%；**sel_f4
  +1.65%/PF 4.583/盈亏比 3.164/回撤 −2.4%（最强）**。S2_1 待拍板② 实证回答：
  开盘卖 PF 3.68 无水分；**sel_f6 "成交层否定"（e3 0.674）撤销——出口依赖**，
  真正卡住打板的是收盘+3% 止损出口而非选择特征。
- M6 前向模拟候选更新为 sel_f4 × 开盘卖或 main × 开盘卖（用户拍板选哪条冻结）。
  证据见 `docs/WALK_FORWARD_S2_2_EVIDENCE.md`。
- **M6 前向模拟设计定稿（用户拍板冻结 main × T+1 开盘卖，L1）**：`docs/
  M6_FORWARD_SIM_DESIGN.md` 落地通过/失败判据（e1–e6 前向复算 + g6 实际成交偏差
  ≤ 阈值）、每日流程（run_daily → v2 单日构建 → 9:25 人工记录 → T+1 开盘卖）、
  记录表 schema、预算（≥2 个自然月，上限 6 个月）与退出纪律；U3（真实竞价价）
  数据源与 M6 记录表衔接。每日信号工具 `m6_daily_signal.py` 与模板待下一轮实现。

### 清扫 S2+选择层（U1 正式引擎：S2 线内叠加 A 级选择特征，全区间验收通过）

- 提交 `e008643` 落地正式 U1 引擎：`schemas/walk_forward_s2_1.json`（冻结绑定
  v2 候选 `99cc8b8`，与 S2 完全一致）、`scripts/walk_forward_s2_1.py`（薄封装
  S2 执行 + 选择层）、`scripts/run_walk_forward_s2_1_dry_run.py`（只读构建器）、
  `scripts/verify_walk_forward_s2_1_dry_run.py`（独立验收，25 项离线测试全过）。
- 选择线：main（S2 基线）/ sel_f6（封单强 `limit_amount_ratio>=0.055595`）/
  sel_f4（首封早 `ll_first_time<=111039.0`），阈值 = v2 冻结合格行（n=6,085）
  中位、验收器从冻结 CSV 重算交叉核对；sel_f2（top3）登记为退化线（题材领涨
  334/334 蕴含 top3）。
- 全区间 dry-run（报告 `fd50df1`，manifest `46626feb...d1d3`，报告提交
  `fd50df1`，独立验收提交 `7bce807`）：pool 1,198 / eligible 334 / 可成交
  main 139（L1=107 L2=24 L3=8）、sel_f6 62（53/6/3）、sel_f4 93（71/16/6），
  数据库写入 0。
- **结论：L1 sel_f4（首封早）e1–e6 全过**——71 笔，均值 +1.14%（main 基线
  +0.63%）、PF 1.618（基线 1.339）、盈亏比 1.054（基线 0.972，e3 缺口补齐）、
  胜率 60.6%、最大回撤 −17.6% → **清扫以来首个可冻结 M6 前向模拟的配置**；
  sel_f6（封单强）5/6（盈亏比 0.674、均值 +0.06%）→ 母样本最强特征 F6 在
  可成交层不成立，否定/弱化登记；L2/L3 样本不足不判。
- 修复记录：`fd50df1` 补 `executable_by_line` 初始化；`7bce807` 验收器路径
  改指 S2_1 文件（报告无需重跑）。证据见 `docs/WALK_FORWARD_S2_1_EVIDENCE.md`。

### U1 情绪×特征交互诊断（打板时点口径，预判已实锤）

- 提交 `5c4836e` 落地设计 `docs/S2_INTERACTION_U1_DESIGN.md` 与只读预判
  `scripts/s2_interaction_precheck.py`（复用 S2 打板时点 simulate，主效应 Welch z
  + BH-FDR q=0.1 + 情绪 3 档交互网格）。
- 主效应（过热过滤后 n=4,707，BH-FDR 通过 6/8）：F1 题材领涨 +1.25%（p=3.4e-04）/
  F2 top3 +0.63%（3.4e-03）/ F3 扩散 +0.42%（9.4e-03）/ F4 首封早 +0.68%
  （3.4e-05）/ F6 封单强 +1.02%（1.3e-09）/ F7 板层 L1 +1.30%（5.8e-06）通过；
  F5 开板 0 次、F8 成交额大无区分度（F8 方向为负）。
- 判定：A 级 5 特征（题材领涨/top3/首封早/封单强/板层 L1，情绪 3 档同号），
  最强 F6 封单强 + F7 板层 L1（三档全显著全正：+0.96%~+1.16% / +1.17%~+1.43%）；
  B 级 F3（冷档 −0.01% 边界反号）；无证据 F5/F8。情绪不升为特征条件开关，
  维持 S2 前置过滤角色。
- 下一步（设计 §5）：立项正式 U1 引擎 = S2 线内叠加选择层（单变量纪律：基线
  题材领涨逐线叠加 F6/F4/F2），实测可成交层 e1–e6，同时推进清扫 S3（地位 F2）
  与 S4（质量 F4/F6）。证据 `docs/S2_INTERACTION_U1_EVIDENCE.md`。


### S2 验收器最后清理（FutureWarning 消除，最终无警告验收提交 d5c86fc）

- `survey_summary` 月份统计 `replace("", float("nan"))` 触发 pandas
  "Downcasting behavior in replace" 警告（`infer_objects` 无法抑制——警告在
  `replace` 内部降级时已发出）；改 `.replace("", None)`（object 列不降级）彻底
  消除，38 项离线测试保持全过；提交 `d5c86fc` 后对全区间报告
  `28a9403` 的独立只读验收无警告通过（`docs/WALK_FORWARD_S2_EVIDENCE.md` §1
  回执已回填），S2 证据闭环完成。

### S2 dry-run 验收器真实数据修复（adj_symmetric_raw 口径 + 交叉核对优先顺序）

- 全区间 dry-run 完成（报告 `28a9403`，manifest `d20b3a2f...b7a6`）：pool 1,198 /
  eligible 334 / 过热 56 行 24 日 / eligible_final 278 / 主交易 278 / 可成交 139
  （L1=107 L2=24 L3=8）/ 交易日 366 / 数据库写入 0；短区间冒烟 L1 eligible=4 /
  executable=4。
- 验收器真实数据触发 3 处修复：① `adj_symmetric_raw` 移出 trades disqualifying
  列表（U13 对称兜底是数据质量标记而非不可成交原因，原误报 331 笔）；② trades×
  pool 决策标志交叉核对按 v1.2 冻结优先顺序（熔断 lockout 先于价格检查、mskip
  占位记录不评估价格类标志）；③ survey_summary 月份统计消除 FutureWarning。
- 新增 3 项回归测试（executable 容忍 adj_symmetric_raw、cb-skip/mskip 优先顺序），
  离线测试 35 → 38 项全过；验收结果与判定已回填
  `docs/WALK_FORWARD_S2_EVIDENCE.md`（L1 主口径可成交层首次转正：均值 +0.63%、
  PF 1.34、胜率 57.9%，弹性门禁 5/6，唯一未过 e3 盈亏比 0.972；L2/L3 负且样本
  不足 → 不冻结 M6，触发 U1 条件改写）。

### S2 dry-run 真实数据修复（短区间/全区间两处构建器 bug，未提交验收）

- 短区间 `KeyError: 'excluded'`：`simulate_s2_account` 的 up 空仓分支在**线候选为
  空表**（该层区间内 0 行）时 `candidates[[]]` 被 pandas 解释为"选 0 列"，导致
  `keep` 丢失全部列。修复为 `candidates.loc[keep_mask]`（空列表选 0 行但保留列）；
  新增回归测试 `test_simulate_empty_candidates_with_skip_branch`（离线 35 项全过）。
- 全区间 `KeyError: 'eligible_final'`：audit `by_layer` 用 `pool` 取
  `eligible_final`，但该列只在 `build_pool_survey` 输出（survey）上；改为
  `survey.loc[...]`（与验收测试夹具口径一致）。
- 修复后冻结候选基线（本地复算）：全区间 pool=1198 / eligible=334（L1=262 L2=49
  L3=23）/ 过热 56 行 24 日 / eligible_final=278；短区间 pool=24 / eligible=4 /
  过热 0 / eligible_final=4。

### 连板清扫 S2 完整引擎实现（题材领涨 + T 日打板时点 + 弹性门禁，待 dry-run）

- 依据 S2 离线预判（2026-08-15：打板时点把 v3 D+1 接力口径的明确负拉回接近零，
  题材领涨是唯一显著正子集，母样本 n=319 +1.05% / PF 1.508，L1 n=248 +1.69% /
  PF 2.06）实现完整引擎：契约 `schemas/walk_forward_s2.json`（frozen_binding 绑
  v2 候选 `99cc8b8` + manifest `430742fc...b5279`；选择=题材领涨；执行=T 日
  `up_limit` 排队买入 → T+1 卖；**对称 adj（U13 强制，禁止复制 v1–v3 单侧兜底）**；
  弹性门禁 e1–e6；对照线 no_overheat / t1_open_exit）+ 计算模块
  `scripts/walk_forward_s2.py`（过热过滤/题材领涨选择/双槽回放/弹性统计与门禁）
  + 只读构建器 `scripts/run_walk_forward_s2_dry_run.py` + 独立验收器
  `scripts/verify_walk_forward_s2_dry_run.py` + 34 项离线测试（24 核心 + 10 验收）。
- 关键实现决策（S2-A/B/C 已拍板）：不截断——所有合格题材领涨全部进入 T 日排队，
  双槽容量即上限；冻结候选内合格题材领涨 334 行（L1=262 / L2=49 / L3=23，
  141 交易日）；过热日全池视角 75 日、题材领涨子集命中 24 日 / 56 行。
- 验收器修复（实现期）：`BOOL_CSV_COLUMNS` 改用 `.get(filename, set())`；
  `rank_in_day/is_top2` 计数括号；`VALID_EXIT_REASONS` 加入空串、`EXIT_BY_LINE`
  检查限定已入场行、`market_state_skip` 不要求清空 `d1_trade_date`（sim 恒写）、
  gross/net 勾稽限定 executable 行。
- 设计/证据文档：`docs/WALK_FORWARD_S2_DESIGN.md`（完整）、
  `docs/WALK_FORWARD_S2_EVIDENCE.md`（预判证据实锤，验收段待 dry-run 后回填）；
  `docs/BOARD_LADDER_S2_TIMING_DESIGN.md` 状态更新、`docs/BOARD_LADDER_SWEEP_DESIGN.md`
  拍板登记更新（S-S0/S-S1/S-S2）。dry-run 需用户执行（沙箱无法连 PostgreSQL）。

### walk-forward v3 冻结件实现、全区间 dry-run 与独立验收（S-D2 最后一轮）

- 提交 `08c5634` 落地 v3 全套冻结件：契约 `schemas/walk_forward_v3.json`
  （frozen_binding 绑 v2 候选 `99cc8b8` + manifest `430742fc...b5279`、M5 基线
  `253bb0e` + manifest `7950021d...6b6e`；新增 `filters.v1_4` 过热/分散过滤与
  `control_lines.d2_open_exit` 描述性对照线）+ 计算模块 `scripts/walk_forward_v3.py`
  （过滤/中性截断/双线模拟/滚动窗口/M5 基线引用）+ 只读构建器
  `scripts/run_walk_forward_v3_dry_run.py` + 独立验收器
  `scripts/verify_walk_forward_v3_dry_run.py` + 23 项离线测试。
- 全区间 dry-run（366 交易日，数据库写入 0）：eligible 6,085→3,740（过热 1,328 行
  /75 日、分散 1,270 行）→ top2 1,014 / 主交易 595 / 可成交 205（L1=99 L2=70
  L3=36）；D+2 开盘对照线可成交 207；manifest SHA-256
  `7f977c7a...05c4`。独立只读验收提交 `78cce3b` 通过（8 张产物逐行哈希/过滤与
  中性截断/撮合与熔断/滚动窗口与分组/门禁与对照线/audit 勾稽全过）。
- **结论：三层 g1/g2/g3 全不过（L2/L3 另加 g5 未过）**——v1.4 过滤只改善母样本
  质量（L1 −0.14% / L2 −0.18% / L3 +0.44%），未传导到成交层（main 均值全负）；
  D+2 开盘卖对照线全负且不优于 D+2 收盘卖（否定"M5 亏损来自 D+2 持有"）。按
  设计 §6 / S-D2：**终止连板/竞价赛道，转 O3（龙虎榜/资金流）或换策略类型，不再
  开 v4**；证据见 `docs/WALK_FORWARD_V3_EVIDENCE.md`。
- 验收修复记录：提交 `78cce3b` 修正验收器 `overheat_days` 口径（原用
  `excluded=="False" & filter_overheat` 恒为 0，改为按 `filter_overheat` 行去重
  交易日，与构建器一致）+ 新增过热日回归测试（离线 54 项全过）。

### walk-forward v3 设计草案（S-D2 预算内最后一轮前提扩展，待实现）

- 依据 M5 证据（三层门禁全不过）与 2026-08-15 离线预判起草
  `docs/WALK_FORWARD_V3_DESIGN.md`：v2 三层池母样本（T+0 口径）整体 −0.34%，
  竞价排序信号分档无正期望子集（`amount_yi` top1 优于竞价信号截断，不重复 v1.1）；
  v1.4 已验证过滤（过热 `max_board_height≥7` 日级空仓 + 分散 `broad_u_concept_count≥3`
  剔除，缺失不填充）搬到 v2 池后 eligible 6,085→3,740，母样本 L1 −0.34%→−0.14%、
  L3 +0.17%→+0.44%，过滤后 `amount_yi` top1 母样本三层全转正（L1 +0.10% /
  L2 +0.09% / L3 +0.29%，胜率 50.6% / 47.3% / 52.3%）——预判只支持"过滤改善池
  质量"，正期望须 walk-forward 实测。
- V3-A（主口径 = v2 池 + v1.4 过滤 + 中性截断 + v1.2 执行冻结）与 V3-B（D+2 开盘
  卖出描述性对照线，T+1 合规）已拍板 A；边界先写明：三层全不过 → 按 S-D2 终止
  连板/竞价赛道转 O3（龙虎榜/资金流），不再开 v4。

## 2026-08-14

## 2026-08-14

### theme_joint_diagnosis v1（H1–H4 题材联合诊断前置，路线图 M4/O1）实现与独立验收

- 按路线图 B2-D8 把 H1–H4 题材联合交互诊断前置到 v2 walk-forward 之前：纯离线（不连
  库、无 --apply、不接入 run_daily.py），输入为两个已验收冻结资产（v2 候选 `99cc8b8`
  + v1.4 pool `d8aac16`，契约 frozen_binding 绑定六文件哈希）。
- 新增全套冻结件：契约 `schemas/theme_joint_diagnosis_v1.json`（主 12 + 敏感性 12
  假设检验、BH-FDR、A/B/none 门禁、18 行 H1×H2/H3/H4 交互）+ 计算模块
  `scripts/theme_joint_diagnosis.py` + 只读构建器 `scripts/build_theme_joint_diagnosis_dry_run.py`
  + 独立验收器 `scripts/verify_theme_joint_diagnosis_dry_run.py` + 10 项单元测试。
- 全区间 dry-run 与独立验收通过（报告 `f8a76409`、manifest SHA-256
  `1721e5ac...91fb89`）：sample=4,387（L1=3,678 L2=535 L3=174）/ diagnosis=21
  （level_a=1、level_b=0、none=20）/ 假设检验 24 / 交互 18 / 交易日 352 / 数据库
  写入 0。
- **结论：无 robust A 级正信号**。L1 H3（`max_is_top3_u_member`）主口径 A 级
  （z=2.873、p=0.0035、q=0.0035、同号窗 91.7%），v2_raw 敏感性 p=0.0996 不显著 →
  gate=True / robust=False / conflict=True；L2 H4（`height_gap`）方向正但 p=0.121
  弱；其余 20 行 none。→ B2-D9 未触发（不升排序），v2 题材联合维度维持仅诊断，
  M5 以中性基线为主进入。
- 登记路线图落点：O1 判据满足（诊断空）→ 进入 O2（v2 walk-forward 带对照线），
  M5 三层全不过则按 O4/S-D2 终止该方向转 O3（龙虎榜/资金流）或换赛道，不再开 v3。
- 同步更新：`docs/THEME_JOINT_DIAGNOSIS_V1_EVIDENCE.md`（证据全文，含实现期修复
  记录）；`docs/STRATEGY_ROADMAP.md`（M4 状态、§2 现状、§7.3 O1 已执行）；
  `PROJECT_STATUS.md`（M4/M5 状态）；`docs/TECHNICAL_INDEX.md`（登记本层资产）。

### walk-forward v2 分层回放（路线图 M5）实现与独立验收

- 按路线图 M5/B2-D8/B2-D9 落点，v2 分层 walk-forward 以中性基线为主口径、L1 H3 /
  L2 H4 为预登记描述性对照线（不判门禁），每层独立账户独立 g1–g6；执行层沿用
  v1.2/v1.4 冻结参数不调参。
- 新增全套冻结件：契约 `schemas/walk_forward_v2.json`（frozen_binding 绑定候选
  `99cc8b8` + manifest `430742fc...b5279`；窗口 60/20、g1–g6、8 张输出）+ 计算模块
  `scripts/walk_forward_v2.py` + 只读构建器 `scripts/run_walk_forward_v2_dry_run.py`
  + 独立验收器 `scripts/verify_walk_forward_v2_dry_run.py` + 30 项单元测试。
- 全区间 dry-run 与独立验收通过（报告 `253bb0e`、验收 `527d131`、manifest SHA-256
  `7950021d...6b6e`）：eligible 6,085 / top2 1,376 / 主交易 801 / 可成交 202
  （L1=91 L2=69 L3=42）/ 市场空仓 384 / 熔断跳过 212 / 交易日 366 / 数据库写入 0。
- **结论：三层门禁 g1/g2/g3/g5 全不过（g4/g6 通过），中性基线无正期望证据**：L1
  mean −1.58% / median −3.74%、L2 −0.81% / −4.14%、L3 −2.77% / −5.38%；最大回撤
  L1 −56.0% / L2 −48.3% / L3 −60.0%；p10 全层 −7.57% ~ −12.52%；g5 全层失败（收益
  集中于单一市场状态/市值分组）。对照线 L1 H3（81 笔可成交 mean −1.76%）、L2 H4
  （46 笔 mean −1.08%）同为负，与 M4 诊断一致。→ 按 O4/S-D2 三层全不过：回前提
  审查（预算内再 1 轮 v3）或转 O3（龙虎榜/资金流），不冻结真实资金、不接入
  `run_daily.py`。
- 实现/验收修复登记：`253bb0e`（构建器：空线守卫、gates 注入 layer）；`527d131`
  （验收器 3 处口径修正：`VALID_PRIMARY_SOURCES` 补 `kpl_list_unconfirmed`、
  `one_word_limit_down_unsellable` 按 D+1 一字跌停入口标记不判出口、g3 p10 改
  pandas 分位逐位一致）。
- 同步更新：`docs/WALK_FORWARD_V2_EVIDENCE.md`（证据全文）；`docs/STRATEGY_ROADMAP.md`
  （M5 状态、§2 现状）；`PROJECT_STATUS.md`（M5 状态与下一步）；`docs/TECHNICAL_INDEX.md`
  （登记本层资产）。

### 策略路线图评审与文档补全（README 导航、PROJECT_STATUS 路线图、v2 待拍板登记）

- 新增 `docs/STRATEGY_ROADMAP.md`（评审版）：把散落在父协议/v1–v1.4/v2 设计与证据中
  的目标与路径收敛为里程碑图 M1–M6（到真实资金前），含通过判据、前提探索预算与退出
  条件；主目标建议修订为"回撤上限内几何增长率最大化（Calmar 型）"，"尽快翻倍"降为
  北极星（待拍板 S-D1）。
- 评审发现并登记（待拍板）：① H1–H4 题材交互诊断前置（B2-D8，候选 CSV 已含全部
  字段可纯离线，用诊断决定 walk-forward 优先级）；② H1–H4 若出现预登记 A 级正信号
  则升为该层排序信号（B2-D9，修订 B2-D4"仅诊断"）；③ 前提探索预算再 1 轮（v3），
  仍无信号则终止赛道（S-D2）；④ 明确 L3 成交大概率 <30 笔只描述不判门禁、前向模拟
  至少 2 个月真实日历不可加速。
- 已知证据边界登记：v1.4 市场情绪 B 级证据（`prev_first_board_count`/`promotion_rate`）
  基于 B2-D7 修正前的泄漏口径，复核只影响 B 级数量、不改变 A 级 = 0 的方向。
- 策略方向评审结论（路线图 §7）：全部已验收证据显示"涨停/连板生态 + 竞价追涨"
  方向**很可能不成立**（正向选股信号 24 特征 + 竞价分全空、唯一有效为负向过滤与
  执行层风控、成交层 g1–g3 从未过）；但差最后两块拼图（H1–H4 题材交互诊断 + 前向
  模拟），不提前宣判；设 O1–O4 优化路径与终止判据（O1 交互诊断空 + O2 成交层负 →
  终止该方向，转龙虎榜/资金流信息源或换赛道，不再开 v3 扩池）。
- 同步更新：`README.md` 文档导航补研究层入口（路线图/父协议/v1/v2 设计/证据/
  walk-forward/特征诊断）；`PROJECT_STATUS.md` 顶部新增"路线图"小节并更新日期；
  `docs/BOARD_LADDER_V2_DESIGN.md` 状态行与待拍板表登记 B2-D8/B2-D9；
  `docs/TECHNICAL_INDEX.md` 登记路线图资产。

## 2026-08-12

### board_ladder v2（连板梯队候选层：板高扩展 ≤4 + 题材联合维度）全套冻结件实现与独立验收

- 按 `docs/BOARD_LADDER_V2_DESIGN.md` 落地前提扩展：候选池从"首板"扩展到
  **三层连板梯队**（L1 首板 / L2 二板 / L3 三+四板合并，N ∈ [1,4]，5 板+ 排除仅作
  环境变量延续），题材联合特征（题材扩散/强度/地位/高度差）**仅诊断输出、不参与排序**
  （B2-D1–D6 已拍板）；排序沿用中性截断（非信号），按 `(trade_date, layer)` 每日每层 ≤2。
- 新增全套冻结件（提交 `b17bf47`）：契约 `schemas/board_ladder_v2.json`（frozen_binding
  绑定事件层 `1c582f6` + 概念研究层 `cd2c8dc` + 竞价研究层 `0711cb4` 六文件哈希）+ 计算
  模块 `scripts/board_ladder_v2.py` + 只读构建器
  `scripts/build_board_ladder_v2_dry_run.py` + 独立验收器
  `scripts/verify_board_ladder_v2_dry_run.py`；核心 13 + 验收器 12 = 25 项新增离线测试。
- **B2-D7 市场情绪口径修正**：`prev_first_board_count`/`promotion_rate` 修正为
  D-1 首板集合（`U 且 ll_limit_times==1`）口径；v1 实现误用下一交易日事件集合，
  属前瞻泄漏（v1.4 诊断中 `promotion_rate` z −4.824 与 `prev_first_board_count` B 级
  结论不可信，须以 v2 口径重跑复核）；仅影响诊断列，不改变候选池与排序。
- 短区间先行（提交 `99cc8b8`，20250116–20250127）：pool 430（L1=321 L2=55 L3=54）/
  eligible 61（L1=47 L2=8 L3=6）/ top2 28 / 8 交易日 / 数据库写入 0。
- 全区间 dry-run 完成（提交 `99cc8b8`）：pool **25,547**（L1=20,191 L2=3,522
  L3=1,834）/ eligible **6,085**（L1=5,270 L2=614 L3=201）/ top2 **1,376** /
  交易日 366 / 空仓日 3；事件口径 U 29,527 / 解析 26,338 / 5 板+ 600 / 未解析 3,189；
  运行目录 `reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038`，
  manifest SHA-256 `430742fc...b5279`，数据库写入 0（transaction_read_only=on）。
- 独立只读验收通过：候选+市场摘要逐行哈希、分层与板高一致性、决策时点、事件层板高
  交叉核对、市场摘要 D-1 首板数交叉核对、audit/manifest 勾稽全部复算一致，数据库写入 0。
- 证据报告 `docs/BOARD_LADDER_V2_EVIDENCE.md` 已产出；按设计 §5 下一步为分层
  walk-forward（每层独立 g1–g6，L3 < 30 笔只描述）与题材交互诊断（H1–H4），
  未过门禁前不冻结真实资金配置。

## 2026-08-08

### 小本金主板首板打板评分模型 v1.4 特征诊断重跑（过滤后母样本）全套冻结件实现与独立验收（2026-08-12）

- 按 `docs/FEATURE_DIAGNOSIS_V1_4_DESIGN.md` 落地信号侧重跑：在 v1.4 过滤后的
  母样本（eligible_final 3,765 / 可成交 3,678）上用 v1.3 **完全相同的 24 特征、
  窗口、分档与判定规则**重跑单特征可预测性诊断，回答"过滤后是否出现新信号 + 评分
  参照列是否仍无区分度"；复用 `scripts/feature_diagnosis.py` 计算模块未修改。
- 新增全套冻结件（提交 `061fcf5`）：契约 `schemas/feature_diagnosis_v1_4.json`
  （frozen_binding 指向 v1.4 候选 `eb33675` + walk-forward v1.4 报告 `d8aac16` +
  manifest `3eb579d2...d56e` + pool_survey `c3d470ce...d1a9`）+ 只读构建器
  `scripts/run_feature_diagnosis_v1_4_dry_run.py` + 独立验收器
  `scripts/verify_feature_diagnosis_v1_4_dry_run.py`；模块 15 + 验收器 8 = 23 项
  新增离线测试。
- 全区间 dry-run 完成（提交 `061fcf5`）：pool 19,619 / mother_sample 3,678 /
  features 24 / **level_a 0 / level_b 6 / level_none 18** / 交易日 290 / buckets
  67 / window_ic 288（12 窗）；运行目录
  `reports/feature_diagnosis_v1_4_20250116_20260728_061fcf54b118_20260812_100802`，
  manifest SHA-256 `f51722c2...95b7`，数据库写入 0（只读本地资产）。
- 正式独立验收通过：feature_ic 24 / feature_buckets 67 / window_ic 288 逐行哈希、
  全区间 IC 与分档、滚动窗口、判定等级、audit 勾稽全部复算一致，数据库写入 0。
- 证据报告 `docs/FEATURE_DIAGNOSIS_V1_4_EVIDENCE.md` 已产出：A 级 0；B 级 6 =
  `ll_open_times`（z +3.108）/ `limit_amount_ratio`（z −3.062）/
  `prev_first_board_count`（z +2.004，新晋）/ `broken_rate`（z +2.567）/
  `promotion_rate`（z **−4.824**，全表最强）/ `score_market`（z −2.011，新晋），
  均因分档方向与 IC 不一致（或分档不可判）未达 A 级；v1.3 两个 A 级
  （`max_board_height`/`broad_u_concept_count`）为**过滤截断消耗**（≤6 / ≤2）
  掉级为无证据，不构成信号消失或反向证据；评分参照列 `score_theme`/`total_score`
  掉级为无证据，过滤后评分体系仍无区分度；按设计 §5，**A 级 = 0 → 回策略前提
  审查**（首板打板前提不成立，讨论终止/换赛道），不进入 v1.5 特征重构、不冻结
  真实资金配置。

### walk-forward v1.4 报告层（候选层风险过滤 + 中性截断）全套冻结件实现与独立验收（2026-08-12）

- 按 `docs/WALK_FORWARD_V1_4_DESIGN.md` 落地报告层：复用 v1.2 框架（市场状态空仓
  `market_state_skip=["up"]`、止损/熔断/双槽/成本参数冻结），候选基线切到 v1.4
  冻结件（`eb33675`，风险过滤 + 中性截断，`is_signal=false` 无评分）；母样本 =
  eligible_final 3,765，Top1 = 每日中性截断第 1 名；滚动窗口去掉评分区分度列，
  改为过滤作用面（`n_filter_overheat/n_filter_dispersion/n_filtered`）+ 中性截断键
  `amount_yi` Spearman 检验（`corr_amount_yi`）。
- 新增全套冻结件（提交 `a116d46`）：契约 `schemas/walk_forward_v1_4.json`
  （frozen_binding 指向 `eb33675` + manifest `06f6c5d5...eae1c`）+ 离线可测模块
  `scripts/walk_forward_v1_4.py`（共享 v1/v1.2 模块未修改）+ 只读构建器
  `scripts/run_walk_forward_v1_4_dry_run.py` + 独立验收器
  `scripts/verify_walk_forward_v1_4_dry_run.py`；模块 29 + 验收器 16 = 45 项离线测试。
- 验收前真实数据触发的 4 处口径修正（均只改验收/计算实现、不改成交与门禁语义）：
  ① 短区间 8 日 < 60 日窗口空转未触发，全区间暴露 `rolling_windows` 缺
  `mother_net_return` 列——改为从 `mother` 映射取值（提交 `85c7fd9`）；
  ② `corr_amount_yi` 的 scipy 依赖改为秩相关无依赖实现（提交 `c0f7ed5`）；
  ③ trades 合法 `exit_reason` 补 `d2_one_word_limit_down`/`held_over_no_price`
  （`002192.SZ` D+2 一字跌停真实触发），held 不变量改绑出口原因、非可执行行豁免
  held-over（提交 `d8aac16`）；④ equity drawdown 舍入容差 1e-6 → 1e-5（构建器用
  未舍入 equity 序列计算、验收器用 CSV 舍入值复算，20260527 差 1.03e-06，沿用 v1.1
  先例，提交 `2214c6f`）。
- 全区间 dry-run 与正式独立验收通过（报告提交 `d8aac16`，验收提交 `2214c6f`，运行
  目录 `reports/walk_forward_v1_4_report_20250116_20260728_d8aac16fa23f_20260812_092947`）：
  eligible 3,765 / top2 579 / 主交易 290 / 可成交 108 / 母样本 3,678 / 交易日 366；
  市场空仓 121 日、熔断跳过 59、held_over 1；manifest SHA-256
  `3eb579d2...d56e`；7 文件逐行哈希 / 撮合与熔断 / 滚动窗口 16 / 分组 20 / 门禁 6 /
  audit 勾稽全部通过，数据库写入 0。
- 证据报告 `docs/WALK_FORWARD_V1_4_EVIDENCE.md` 已产出：门禁 g1 mean −0.98% /
  median −3.69%（未过）、g2 −66.63%（相对 v1.2 −44.82% 恶化）、g3 p10 −7.32%
  （未过）、g4 通过、g5 首次失败（range 组 share 1.508）、g6 预判通过；母样本
  mean +0.58% / median −0.55% / p10 −8.11%（v1.2 +0.04% / −0.82% / −8.48%）——
  过滤改善池质量、未改善 top1 成交期望；`corr_amount_yi` |ρ| max 0.094、方向翻转，
  中性截断键无无意选股证据；结论：按 §10 门禁失败为必须触发，不冻结真实资金配置，
  下一迭代在 v1.4 过滤后的 3,765 母样本上重跑 v1.3 特征诊断（信号侧）。

### 小本金主板首板打板评分模型 v1 设计草案

- 新增 `docs/FIRST_BOARD_SCORING_V1_DESIGN.md`，与已冻结边界
  `docs/YOUZHI_FIRST_BOARD_RESEARCH_PROTOCOL.md` 共同构成 T4 冻结件：定义候选池
  （昨日首板 + 主板 + 成交额 + 非一字板 + 事件质量门禁）、特征-决策时点矩阵（四个
  研究层接入，竞价字段受 D6 约束）、透明线性评分骨架（权重冻结、缺失显式标记、
  ≤2 只/日截断）与开发/验证切分（交集窗口 20250116–20260728、时间顺序 walk-forward、
  前向模拟 ≥40 日 / ≥30 笔）。
- 登记决策点 D9（ST 单边事件是否纳入候选母集，v1 默认排除）与 D10（创业板是否启用，
  v1 默认否）；D6/D7/D8 在本文给出 v1 默认（竞价不参与盘中、直接使用
  `limit_event_normalized`、读冻结 CSV 不建研究库）。
- 新增 `docs/FIRST_BOARD_DECISION_CHECKLIST.md`：D6–D10 逐项拍板清单（选项、
  v1 推荐、影响、状态留白），供冻结清单前定稿；拍板结果将同步决策登记表与设计文档。
- 拍板交易纪律（2026-08-08）：目标改为小本金几何增长（“尽快翻倍”优先）；集中 Top1、
  允许并强制空仓；止损锚点 = D+1 9:25 竞价价（跌破锚 × (1-3%) 触发，机械市价卖出，
  D+1 盘中止损为父协议“D+2 首次可卖”的显式例外）；纳入熔断（连续 3 笔止损或单月
  回撤 -12% → 强制空仓）；基准定三层对照（首板母样本等权 / 沪深300+万得全A /
  Calmar 型几何收益÷回撤）。登记为决策点 D11/D12 并写入
  `docs/FIRST_BOARD_DECISION_CHECKLIST.md` 与 `docs/FIRST_BOARD_SCORING_V1_DESIGN.md`
  §1/§6.1。
- 新增 `docs/FIRST_BOARD_LEGACY_REVIEW.md`（2026-08-09）：定向核对旧“逆势容量首板”
  母集实现（`scripts/export_report.py::get_strategy_picks`，全部 D 日收盘后可知、
  无穿越）与父协议/v1 差异：`vol_ratio>1.2`、Top8 截断、市场/上市时长/一字板过滤为
  口径缺口，v1 不继承为硬条件但保留对照标记；旧 prompt “9:25 竞价达标红线”登记为
  D6 通过前禁用项，旧“-5%~-8% 止损”与 v1 竞价价锚 3%（D11）并列记录；基准
  -9.593%（457 样本）确定双轨复算路径（`strategy_picks_versioned` `69b45c26...`
  旧口径锚点 + v1 事件层母样本独立统计，不混算）。
- 新增 `docs/FIRST_BOARD_SCORING_V1_DESIGN.md` §10 版本迭代与反馈通道（2026-08-09）：
  证据驱动、单变量变更（每版本只动一个维度）、量化触发条件（门禁失败/实际成交偏差
  连续超 50bp/数据源缺口为必须触发；能力解锁、特征失效、规则变化为允许触发；短期
  亏损与情绪性判断禁止触发）、新版本全套冻结件 + 同门禁 + 可回滚、前向模拟人工记录
  为唯一实际执行反馈源。
- 拍板 D6–D10（2026-08-09，全部按 v1 推荐 A）：竞价历史保持 unknown 仅事后诊断
  （w5=0）、直接使用 `limit_event_normalized` v1、读冻结 CSV 不建研究库、排除 ST、
  创业板不启用维持 `main_board_only`；同步 `docs/FIRST_BOARD_DECISION_CHECKLIST.md`、
  设计文档 §8 与决策登记表。
- 实现首板评分 v1 候选构建器（2026-08-09）：
  - 新增 `schemas/first_board_scoring_v1.json` 契约：候选池硬条件（U 首板 + 事件质量
    门禁 + 主板 + 非 ST + 上市≥60 日 + 成交额>5 亿 + 非一字板）、固定断点评分
    （权重 0.25/0.25/0.25/0.25/0.0，min_score 0.5，每日 ≤2 只）、输出列契约；
  - 新增 `scripts/first_board_scoring.py` 离线可测计算模块：候选池判定、市场情绪、
    分项评分（缺失显式标记）、排名截断、行哈希；
  - 新增 `scripts/build_first_board_scoring_dry_run.py` 只读构建器：输入三个研究层
    冻结产物 + 六张表只读 SQL，按日流式输出 `candidates.csv.gz` +
    `market_summary.csv.gz` + audit/summary/manifest；无 `--apply`、只读事务；
  - 新增 `tests/test_first_board_scoring_dry_run.py` 14 项离线测试全部通过；
    离线测试累计 241 项通过（4 项 PostgreSQL 只读集成测试按设计跳过）。
- 首板评分 v1 候选构建器首次短区间 dry-run 与口径修正（2026-08-09）：
  - 20250116–20250131 短区间 dry-run 完成（8 交易日 / 317 条 U 首板事件），定位
    `limit_details` 在该区间 0 行导致全量 `first_limit_time_unreliable`；
  - “非一字板”判定来源改为事件层 `ll_first_time`（`raw_limit_list_d` 源，秒数
    HHMMSS，交集窗口 317/317 有值），排除 `ll_zero_time_sentinel` 与首封 ≤ 09:30:00
    （94500）开盘瞬间；同步契约 `schemas/first_board_scoring_v1.json`、
    `scripts/first_board_scoring.py`、构建器（移除 `limit_details` 依赖、`ll_open_times`
    改事件层）与设计文档 §3.4；`limit_details` 回填后 v1.1 再切换；
  - 修复 dry-run 输出前 rename 后 manifest 哈希路径失效 bug；测试 15 项通过。

### 首板评分 v1 全区间 dry-run 与独立验收器（2026-08-09）

- 于干净提交 `449f626` 完成 20250116–20260728 全区间只读 dry-run：19,619 条 U 首板
  事件 / 6,139 合格 / 614 条 top2 / 369 交易日 / 366 个首板日，数据库写入 0、
  `transaction_read_only=on`。运行目录
  `reports/first_board_scoring_dry_run_20250116_20260728_449f6263e354_20260809_185219`，
  manifest SHA-256 `108c205c...dce1f`。
- 修复并列排名与竞价 D+1 匹配（提交 `449f626`）：`rank(method="first")` 使单日
  top2 ≤2（原 `min` 法 61 天超限、单日最多 5 只）；竞价键集改按 D+1 日构建（原用
  D 日键导致 `d1_*` 全部为空，修复后非空率 84.5%–85.3%）。
- 新增独立验收器 `scripts/verify_first_board_scoring_dry_run.py` 与 8 项离线测试：
  逐行复算行哈希（复刻 `hash_series` 内存格式化：数值 `%.10g`、bool 列 `1/0`、
  `max_is_top3_u_member` 原文、排除行 `rank_in_day`→`<NA>`）、业务键唯一、排除原因
  一致性、评分分量/总分重算、missing 标签↔空特征映射、单日 top2≤2 与排名排列、
  决策时点、audit/manifest/输入三 manifest 哈希勾稽、数据库写入 0。
- 独立验收（`check_environment=False` 预跑）：candidates 19,619 行与
  market_summary 369 行逐行哈希全部通过、评分与排名全部通过、audit 全部勾稽；
  复算 manifest SHA-256 与构建器打印一致。
- 竞价层数据质量登记：`stk_auction` 研究层在 20250909–20260203 连续 97 个交易日
  SZ/BJ 为 0、SH 每日常见约 8,000 个代码（窗口外约 3,400），疑似回补期口径异常；
  首板 `d1_*` 竞价字段在该窗口对沪深候选缺失（总缺失率约 14.7%，另含 BJ 系统性
  缺失与 20260728 窗口尾日无 D+1）；竞价权重 w5=0、决策时点仅事后，当前不污染
  评分，已作为 v1 已知限制登记。

### walk-forward 报告工具实现（2026-08-09）

- 新增 `schemas/walk_forward_v1.json` 冻结参数契约：滚动窗口 W=60/H=20、执行参数
  （双资金槽、成本 20bp、止损 X=3%、滑点 0.5%、D+1 open 近似买入与止损锚、熔断
  连续 3 笔止损/近 20 日回撤 -12%、一字板容差、公司行动连续性容差）、基准配置
  （上证/深成/创业板指、旧口径锚点 `69b45c26...`、-9.593% 锚、门禁阈值）与输出列契约。
- 新增 `scripts/walk_forward.py` 离线可测计算模块：D+1 前向模拟回放（买入/止损保守
  成交价/一字涨停不可买/一字跌停不可卖顺延/熔断/空仓/双槽权益 MTM）、母样本等权
  收益、滚动窗口稳定性（区分度与分项相关性）、分组绩效（月/市场状态/市值三分位）、
  父协议 §6 六项门禁判定、指数机会成本与 Calmar。
- 新增 `scripts/run_walk_forward_dry_run.py` 只读构建器：绑定候选构建器冻结提交
  `449f626` 与 manifest SHA-256（`108c205c...dce1f`）、要求干净工作树；输入
  `candidates.csv.gz` + `daily_price`/`index_daily`/`strategy_picks_versioned`
  只读 SQL；输出 `pool_survey/survey_summary/rolling_windows/group_performance/
  trades/equity/gates` + audit/manifest（0700/0600、逐行 `row_hash`）；旧口径锚点
  尽力而为并披露不可用原因；无 `--apply`、不写数据库。
- 新增 `tests/test_walk_forward_dry_run.py` 18 项离线测试全部通过（哈希格式化、
  一字板判定、公司行动、盈利/止损/不可买/不可卖/无行情、连续止损熔断 5 日、
  回撤熔断至月末、双槽轮换、母样本、滚动窗口、分组、门禁、指数基准、Calmar）；
  离线测试累计 268 项通过（4 项 PostgreSQL 只读集成测试按设计跳过）。

### 首板评分 v1 独立验收器正式验收与 walk-forward 报告设计草案（2026-08-09）

- 于干净提交 `6b7618b` 执行首板评分 v1 独立验收正式通过：冻结提交 `449f626`，
  candidates 19,619 行 + market_summary 369 行逐行哈希全部复算一致、业务键唯一、
  决策时点/评分与排名/audit 勾稽全部通过；manifest SHA-256 复算一致
  （`108c205c...dce1f`）；数据库写入 0。新增验收器
  `scripts/verify_first_board_scoring_dry_run.py` 与 8 项离线测试、对应测试文件
  `tests/test_verify_first_board_scoring_dry_run.py`；离线测试累计 250 项通过
  （4 项 PostgreSQL 只读集成测试按设计跳过）。
- 新增 `docs/WALK_FORWARD_V1_REPORT_DESIGN.md` 设计草案（2026-08-09）：定义 T4 第 4
  步“已见样本 walk-forward 报告”——母样本/候选漏斗走查（19,619→6,139→614）、
  时间顺序滚动窗口（W=60/H=20 建议，权重冻结仅报告稳定性）、D+1 前向模拟回放契约
  （D+1 open 近似买入与止损锚、一字涨停不可买、一字跌停不可卖顺延、滑点保守取法、
  熔断/空仓）、三层基准（母样本等权双轨、指数机会成本、Calmar）、输出清单
  （pool_survey/rolling_windows/trades/equity/gates）与独立验收器约定；登记待拍板项
  WF1–WF5（滚动窗口参数、止损滑点、买入近似、沪深300/全A 指数可用性、Top2 变体）。

### walk-forward v1 全区间 dry-run 与独立验收器（2026-08-09）

- 于干净提交 `887ed03` 完成 20250116–20260728 全区间只读 dry-run（短区间
  20250116–20250127 先行验证并完整跑通）：pool_survey 19,619 行 /
  survey_summary 397 行 / rolling_windows 16 行 / group_performance 23 行 /
  trades 322 行 / equity 368 行 / gates 6 行；eligible 6,139、top2 614、
  可成交 114（d2_close 59 + stop_loss 55）、一字涨停不可买 3、熔断跳过 205、
  母样本可成交 5,987、交易日 366；双槽权益末值 0.648/0.214、最大回撤 -60.68%；
  门禁预判 g1–g3 未过、g4–g6 通过（属设计 §10.2 的 v1.1 触发证据而非工具 bug）；
  数据库写入 0、`transaction_read_only=on`。运行目录
  `reports/walk_forward_v1_report_20250116_20260728_887ed03a3a8b_20260809_233516`，
  manifest SHA-256 `075fdbb7...94ff`。
- 修复与口径：end-date 自动吸附至最近交易日；空表按契约列写出并修复 manifest 哈希
  路径 bug；全区间重跑绑定新提交 `887ed03`（旧 `b864553` 运行目录保留作对照）。
- 数值核验（宽容差证伪）：止损保守成交价、净值日收益、账户均值三项不变量用
  ≤1e-5 容差全部通过，确认为浮点舍入而非口径 bug；止损触发价、net=gross−cost、
  sleeve 轮换、回撤、熔断标记与原因均精确一致。
- 新增独立验收器 `scripts/verify_walk_forward_dry_run.py` 与 12 项离线测试：逐行复算
  row_hash（7 个产物文件全量一致）、业务键唯一、撮合/熔断/空仓/sleeve/止损触发与
  保守成交价、equity 净值关系、rolling_windows 全字段复算（以 pool 交易日为日历并
  经窗口边界校验）、group_performance 全维度复算（月/市场状态/市值三分位，市场
  状态用冻结候选目录 `market_summary.csv.gz` 重建 SH 20 日累计涨幅）、
  survey_summary、母样本统计与 Calmar、g1–g6 六项门禁逐项、audit/manifest/候选
  清单哈希勾稽、数据库写入 0；篡改拒绝测试覆盖文件哈希/逐行哈希/重复业务键/
  交易与净值不变量/分组/门禁/audit 计数/清单声明/候选输入。
- 独立验收预跑（`check_environment=False`）通过：7 个文件逐行哈希一致、撮合与熔断
  全部通过、滚动窗口 16/16、分组 23/23、门禁 6/6、母样本 5,987 与 Calmar 一致、
  audit/manifest 全部勾稽；manifest SHA-256 复算 `075fdbb7...94ff` 与构建器一致；
  候选清单绑定（契约 frozen_binding + market_summary 哈希）通过。
- 全量离线测试 283 项通过（4 项 PostgreSQL 只读集成测试按设计跳过）。

### walk-forward v1 门禁预判与 v1.1 触发证据（2026-08-10）

- 独立验收器正式验收通过：干净提交 `efe0171` 下复跑
  `scripts/verify_walk_forward_dry_run.py` 全部通过（冻结提交 `449f626` / 报告提交
  `887ed03`；7 文件逐行哈希、撮合与熔断、滚动窗口 16/16、分组 23/23、门禁 6/6、
  audit 勾稽、数据库写入 0；manifest SHA-256 复算 `075fdbb7...94ff` 一致）。
- 登记门禁预判（父协议 §6）：g1 未过（mean −1.55% / median −3.70%，114 笔可成交）、
  g2 未过（最大回撤 −60.68%）、g3 未过（p10 −6.94%，母样本 p10 −8.48%，锚
  −9.593%，有收敛但不足）、g4/g5/g6 通过；预判不等于真实前向模拟门禁。
- 新增 `docs/WALK_FORWARD_V1_EVIDENCE.md`（2026-08-10）：§10.2(5) v1.1 特征审查
  触发证据——合格全样本（n=5,987）total_score 与母样本净收益 corr −0.0160，高分
  三档 mean +0.10% / +0.66% / −0.70%（方向翻转）；四分量全部 \|corr\| ≤ 0.012；
  滚动窗口 16/16 discrimination_gap 近零、corr_theme 13/16 为负、corr_market 13/16
  为负；可成交 114 笔三分位仅均值弱单调；熔断跳过 205/322（63.7%）；市场状态 up
  组贡献 70.4% 亏损、down 组唯一为正；双槽收益不对称（sleeve1 15/15 月份为负，
  Welch p≈0.059、置换月份计数 P≈0.26%，纳入 v1.1 机制复核）；概念类特征缺失
  26.1%（全池）/ 15.2%（合格）；D6 竞价字段仅登记诊断（d1_gap_pct corr −0.0154）。
- 结论：v1 评分无选股信息量，不建议直接冻结 v1 真实资金前向模拟；登记待拍板
  V1.1-D1–D5（变更维度拆分 / 概念缺失处理 / 市场状态过滤 / 双槽机制复核 /
  冻结时点），下一步走数据能力版本（D6 竞价 `available_at` 回填）→ v1.1 特征集版本
  → 交集窗口对比报告。

### V1.1 拍板与 D6 竞价 `available_at` 回填设计（2026-08-10）

- V1.1-D1–D5 已拍板（无异议，登记于 `docs/WALK_FORWARD_V1_EVIDENCE.md` §5）：
  D1=A 数据能力路径（D6 竞价 `available_at` 回填 → v1.1 特征集版本）、D2=概念缺失
  惩罚、D3=市场状态过滤暂缓、D4=双槽机制并行只读复核、D5=暂缓冻结 v1 前向模拟配置
  并立即开始每日人工 9:25 竞价记录。
- 新增 `docs/STK_AUCTION_AVAILABILITY_BACKFILL_DESIGN.md`（2026-08-10，设计草案）：
  对 D6（2026-08-09 “保持 unknown”）的显式修订——`raw_stk_auction` 2,908,410 行
  （20250116–20260806，376 日）由 `availability_quality='unknown'/available_at=NULL`
  回填为 `documented`/`09:29:00+08`（9:26–9:29 可得窗口保守末端，PIT 安全且早于
  9:30 买入决策）；数值列与 `source_row_hash` 不变；发布链路对齐
  `kpl_concept_cons`/`stk_auction` 先例（计划 → 备份 → 隔离演练 → dry-run → 正式
  发布三重确认 → 独立验收 → 按 `run_id` 回滚）；研究层断言同步放宽并重跑 dry-run
  （`decision_time_scope` 翻转为 `pre_open`、`eligible_pre_open=true`）；本版本不新增
  评分特征/权重（单变量纪律）。待拍板 D6-1–D6-4。

### D6 回填工具链实现（2026-08-10）

- 新增 7 个文件（命名前缀 `stk_auction_availability`：共享模块 + 5 个 CLI 工具 +
  验收 SQL；30 项离线测试通过，全量离线
  313 项通过 / 4 项 PostgreSQL 只读集成测试按设计跳过）：
  - `scripts/stk_auction_availability.py`：共享模块（状态断言、计划/备份校验、
    `available_at` 规则 `(to_date+09:29:00) AT TIME ZONE Asia/Shanghai`）；
  - `scripts/prepare_stk_auction_availability_plan.py`：只读生成发布计划（绑定提交与
    脚本哈希，前置断言全表 `unknown/NULL`）；
  - `scripts/backup_stk_auction_availability_target.py`：发布前只读备份受影响行
    （业务键 + 溯源列 + `source_row_hash`，流式写 gzip CSV）；
  - `scripts/publish_stk_auction_availability.py`：默认整事务回滚 dry-run，
    `--apply --confirm-target stock_db --confirm-rows 2908410` 才提交；同事务写运行
    台账（`run_mode='backfill'` + `source_parameters.operation=
    'availability_quality_backfill'`，沿用既有枚举不新增迁移）；
  - `scripts/rollback_stk_auction_availability.py`：按发布回执 `run_id` 精确回滚
    （恢复 `unknown/NULL` 并删除本回填运行台账）；
  - `scripts/verify_stk_auction_availability.py` + `sql/validate_stk_auction_
    availability.sql`：独立只读验收双轨（备份 CSV 与库表流式逐行复算业务键/
    `source_row_hash`/`documented`/`available_at` 规则；psql 逐项 PASS/FAIL）。
- 设计文档 §5/§10 已同步为实际工具名与流程；待拍板 D6-1–D6-4 后进入隔离测试库
  演练 → 生产 dry-run → 正式发布。

### D6 回填隔离演练运行手册（2026-08-10）

- 新增 `docs/STK_AUCTION_AVAILABILITY_RUNBOOK.md`：D6 竞价 `available_at` 回填的
  隔离测试库演练与生产发布执行手册，覆盖建库 → 008 迁移（`-v dry_run=1` 演练 +
  正式）→ `pg_dump` 生产快照灌入（`limit_event_ingest_runs` + `raw_stk_auction`
  数据，满足外键）→ 测试库计划/备份 → 发布 dry-run → 正式回填（`--apply
  --confirm-target stock_db_stk_auction_availability_test_20260810
  --confirm-rows 2908410`）→ 双轨独立验收（`verify_*` + psql 验收 SQL）→ 回滚
  dry-run → 正式回滚 → `unknown/NULL` 恢复确认；含权限边界、失败与回滚规则、
  执行记录留白。生产发布（§6）待单独授权。
- 设计文档 §10、DEVELOPMENT_STANDARD D6 行、PROJECT_STATUS、TECHNICAL_INDEX
  已同步登记执行手册；下一步：拍板 D6-1–D6-4 → 在测试库
  `stock_db_stk_auction_availability_test_20260810` 执行演练并记录 run_id 与验收
  结果 → 生产 dry-run → 正式发布。

### D6 隔离演练第 1 轮与验收 SQL 修复（2026-08-10）

- 隔离测试库 `stock_db_stk_auction_availability_test_20260810` 演练第 1 轮执行：
  008 迁移、生产快照灌入（2,908,410 行）、计划（绑定 `c893e73`）、备份
  （2,908,410 行全 `unknown/NULL`）、发布 dry-run（自动回滚）、正式回填（`run_id`
  `66d8ebde-3dbb-43c1-9568-e86494c4b823`，2,908,410 行翻转为
  `documented`/`09:29:00+08`）、独立验收器逐行复算通过（rows/keys/hash_matches
  均 2,908,410）、psql 独立验收 10 项检查全部 `t`。
- 发现缺陷并修复：`sql/validate_stk_auction_availability.sql` 最终聚合
  `SELECT bool_and(passed) AS all_checks_passed FROM checks` 因 CTE 作用域（第二条
  独立语句不可见）报 `relation "checks" does not exist`；第一版修复（`CREATE TEMP
  TABLE AS`）在只读事务被禁止（`cannot execute CREATE TABLE AS in a read-only
  transaction`，演练第 2 轮实测）；最终采用仓库先例
  （`validate_stk_auction_publication.sql`）：聚合查询前重复声明同一 `checks` CTE
  （两段正文哈希一致），逐项列表与聚合各自独立可读，只读事务下可执行。
- 流程影响：验收 SQL 属于发布资产（脚本哈希绑定计划），修复后旧计划失效；提交后
  需重新生成计划并复跑演练第 2 轮，完成最终验收记录后再进入生产 dry-run。

### D6 隔离演练收口与 D6-1–D6-4 拍板（2026-08-11）

- D6-1–D6-4 已拍板（2026-08-10，按建议全部 A）：`available_at=09:29:00+08`（窗口
  保守末端）/ `availability_quality='documented'`（规则依据，与未来 `observed` 区分）
  / 研究层 `pit_safe_historical_claim=true`（audit 注明 documented 规则依据）+
  `observed_forward_required_for_pit_claim=false`（前向模拟人工记录转为纪律校准）/
  与 v1.1 特征集版本分离（本版本只做能力解锁与标志翻转）。
- 隔离测试库演练第 3 轮收口通过（测试库 `stock_db_stk_auction_availability_test_20260810`
  保留供审计）：计划绑定提交 `ad0a7ea`（plan SHA-256 `af20e43b...52f3`）、备份
  2,908,410 行全 `unknown/NULL`（backup SHA-256 `912afc4f...63f9`）、发布 dry-run
  回滚、正式回填 `run_id` `58019d5c-5701-4a07-aed5-e27a34e4da33`（回执
  `..._58019d5c5701_20260810_233747.json`，status `published`）、独立验收器
  rows/keys/hash_matches 均 2,908,410、psql 独立验收 10 项检查全部 `t` 且聚合
  `all_checks_passed=t`（输出“独立只读验收通过”，验收 SQL 修复生效）；
  正式回滚已提交（回执 `..._58019d5c5701_20260811_082043.json`，status
  `rolled_back`），恢复确认 total 2,908,410 / unknown_null 2,908,410 /
  documented 0 / backfill_runs 0；重复回滚调用被“回滚前必须全 documented”防御性
  拒绝（预期行为）。
- 生产库未触碰；下一步：重新生成生产计划与备份 → 生产 dry-run → 正式发布（需单独
  授权）→ 重跑研究层 dry-run（`decision_time_scope` 翻转为 `pre_open`）→ v1.1
  特征集版本。

### D6 生产发布完成（2026-08-11）

- 生产 `stock_db` 正式回填完成：`run_id` `fa3d940e-67a6-47c2-8d55-22832095649c`，
  `raw_stk_auction` 2,908,410 行（20250116–20260806，376 日）由
  `unknown`/`NULL` 翻转为 `documented`/`09:29:00+08`，数值列与 `source_row_hash`
  不变；计划绑定提交 `07d67e0`（plan SHA-256 `dfcf1727...812f`）、备份 SHA-256
  `a051c4f1...44d7`、生产 dry-run 回执 `..._091123.json`（`rolled_back`）、正式回执
  `reports/stk_auction_availability_stock_db_fa3d940e67a6_20260811_092804.json`
  （status `published`、`transaction_committed=true`，runs 1）。
- 双轨独立验收通过：验收器 rows/keys/hash_matches 均 2,908,410、`available_at`
  规则 `09:29:00 Asia/Shanghai`、库表与备份逐行一致；psql 独立验收 10 项检查全部
  `t`、聚合 `all_checks_passed=t`。
- 至此 D6 数据能力版本完成：设计（`f4f2ae7`）→ 工具链（`117db8f`）→ 演练收口
  （`07d67e0`）→ 生产发布（本记录）。下一步：重跑研究层 dry-run（断言放宽为
  `documented`/`available_at NOT NULL`，`decision_time_scope` 翻转为 `pre_open`）
  → 独立验收 → v1.1 特征集版本（竞价强度/高开过滤 + 概念缺失惩罚）→ 交集窗口
  walk-forward 对比报告。

### stk_auction 竞价研究层 v1 翻转为 pre_open（D6 发布后重跑前置）

- 按 D6 拍板（方案 A：历史行按 9:26–9:29 可得回填 `available_at`）翻转竞价研究层
  v1 决策时点口径：`schemas/stk_auction_research_v1.json` 的
  `decision_time_policy` 改为 `historical_default="pre_open"`、
  `eligible_pre_open=true`、`pit_safe_historical_claim=true`、
  `observed_forward_required_for_pit_claim=false`；
  `scripts/stk_auction_research.py` 的 `DECISION_VALUES` 与模块说明同步
  （`decision_time_scope="pre_open"`）。
- `scripts/build_stk_auction_research_dry_run.py` 输入质量断言由“全表
  `unknown`/`NULL`”放宽为“全表 `availability_quality='documented'` 且
  `available_at IS NOT NULL` 且 `history_quality='documented_history'`”，
  manifest 中硬编码决策时点同步为 `pre_open`；独立验收器
  `scripts/verify_stk_auction_research_dry_run.py` 从模块导入
  `DECISION_VALUES`，无需改动。
- 测试期望同步：`tests/test_stk_auction_research_dry_run.py` 契约决策点断言、
  `test_decision_fields_pre_open`（原 `post_close_only`）与市场摘要决策字段改为
  `pre_open`/`true`；`docs/STK_AUCTION_RESEARCH_V1.md` §1/§4/§7 改为
  `documented` 口径并登记 D6 已拍板。
- 边界未动：首板评分 v1 契约（`first_board_scoring_v1.json`、
  `limit_event_normalized_v1.json`）保持 `auction_scope=post_close_only`，
  竞价字段由 v1.1 特征集版本消费；`kpl_concept_cons` 研究层不在本次范围。
- 修复验收器测试夹具的硬编码（`tests/test_verify_stk_auction_research_dry_run.py`：
  manifest `decision_time_policy` 与 audit `required` 同步为 `documented`/`pre_open`，
  提交 `0711cb4`）；全量相关离线测试 27 项通过。
- 全区间 dry-run 重跑完成（2026-08-11，干净提交 `0711cb4`）：
  `auction_stock_day` 2,908,410 行 / `auction_market_day` 376 行 / 376 日，
  与 v1 基线行数一致，仅决策时点字段翻转为 `pre_open`/`true`；数据库写入 0、
  `transaction_read_only=on`；运行目录
  `reports/stk_auction_research_dry_run_20250116_20260806_0711cb4530b7_20260811_115551`，
  manifest SHA-256 `8c47f8b5...f1920c4`。
- 独立验收通过（2026-08-11，`scripts/verify_stk_auction_research_dry_run.py`）：
  冻结提交 `0711cb4`、CSV 逐行哈希全部通过、决策时点全部通过、业务键全局唯一、
  数据库写入 0。下一步：v1.1 特征集版本（竞价强度/高开过滤 + 概念缺失惩罚）→
  交集窗口 walk-forward 对比报告。

### 小本金主板首板打板评分模型 v1.1 特征集版本设计草案（2026-08-11）

- 新增 `docs/FIRST_BOARD_SCORING_V1_1_DESIGN.md`：v1.1 特征集版本设计草案，变更
  维度按 §10.3 单变量纪律锁定为“特征集”两项——①激活竞价分（消费 D6 数据能力，
  `auction_scope` 翻转为 `pre_open`，新增第 5 分项，等权机械重排 5×0.20）；②概念
  缺失惩罚（V1.1-D2，`total_score` 减去冻结常量，草案 0.10）。候选池硬条件、止损/
  熔断/截断参数、市场范围均不动。
- 决策时点语义：候选池仍在 D 收盘后定义，D+1 9:25–9:29 竞价可得后追加竞价分并
  重排/截断（实际选股时点 = D+1 盘前 9:29），买入从 9:30 连续竞价模拟（纪律不变）；
  竞价研究层输入切换为 pre_open 产物（提交 `0711cb4`）。
- 竞价分设计原则依据 v1 证据（`d1_gap_pct` corr −0.0154、高 gap 档收益更差）定为
  “过滤极端高开 + 弱单调强度”，不采用越高越好直觉；概念缺失惩罚只针对无题材归属
  数据（84.8% 非空样本不受影响）。
- 提出待拍板 V1.1-D6（高开过滤软分项 vs 候选池硬条件，草案推荐硬条件）、
  V1.1-D7（竞价分子分组成与断点）、V1.1-D8（概念缺失惩罚常量 0.10）；拍板后按
  §10.4 全套冻结件实现（新契约 `first_board_scoring_v1_1.json` + 计算模块 +
  构建器 + 独立验收器，walk-forward 复用 `--candidates-dir`）。

### 小本金主板首板打板评分模型 v1.1 特征集版本工具实现（2026-08-11）

- V1.1-D6–D8 已拍板（2026-08-11，按草案建议全部 A）：D6=高开硬过滤
  `non_one_word_open_gap=true`、`max_d1_gap_pct=8.0`（可观测时排除，exclude reason
  `one_word_open_gap_risk`）；D7=竞价分四子分断点（`auction_gap_pct`/
  `auction_amount_rank`/`auction_volume_ratio`/`auction_gap_positive_ratio`）；
  D8=`concept_missing_penalty=0.10`。已写入设计文档与契约。
- 新增 `schemas/first_board_scoring_v1_1.json`：v1.1 冻结契约（等权 5×0.20、
  `auction_scope=pre_open`、`min_total_score=0.5`、候选池高开硬过滤、竞价断点、
  概念缺失惩罚；输出新增 `concept_missing_penalty_applied` 列）。v1 契约原样保留。
- 新增 `scripts/first_board_scoring_v1_1.py` 计算模块：复用 v1 共享函数
  （哈希/断点/候选池/市场指标/排名），重写 `candidate_pool_eligible`（+高开过滤）、
  `score_components`（+竞价分、返回概念缺失标记）、`total_score`（−惩罚）。
- 新增 `scripts/build_first_board_scoring_v1_1_dry_run.py` 只读构建器：竞价研究层
  输入切换为 pre_open 产物（提交 `0711cb4`）；输出
  `first_board_scoring_v1_1_dry_run_<区间>_<提交>_<时间戳>/`，audit 新增
  `concept_missing_penalized` 计数。
- 新增 `scripts/verify_first_board_scoring_v1_1_dry_run.py` 独立验收器：决策时点
  断言 `pre_open`、竞价分 0–1 复算、概念缺失惩罚逐行复算、`one_word_open_gap_risk`
  原因计数、audit 惩罚计数勾稽。
- 新增 `tests/test_first_board_scoring_v1_1_dry_run.py`（18 项）与
  `tests/test_verify_first_board_scoring_v1_1_dry_run.py`（8 项）离线测试全部通过；
  全量离线 339 项通过（4 项 PostgreSQL 只读集成测试按设计跳过）。
- 全区间 dry-run 完成（2026-08-11，干净提交 `1be47a1`）：19,619 事件 /
  eligible 5,970 / top2 676 / `concept_missing_penalized` 5,122 / 369 交易日，
  数据库写入 0、`transaction_read_only=on`；运行目录
  `reports/first_board_scoring_v1_1_dry_run_20250116_20260728_1be47a1adf37_20260811_123747`，
  manifest SHA-256 `7026ebce...f0`。
- 与 v1 基线（提交 `449f626`：eligible 6,139 / top2 614）对比：eligible 减少 169
  （`one_word_open_gap_risk` 高开硬过滤）、top2 增加 62（竞价分进入总分后排序变化）、
  概念缺失惩罚 5,122 笔（与 v1 全池概念缺失数一致）。
- 独立验收通过（2026-08-11，`scripts/verify_first_board_scoring_v1_1_dry_run.py`）：
  冻结提交 `1be47a1`、CSV 逐行哈希/决策时点 `pre_open`/评分与排名/audit 勾稽全部
  通过、数据库写入 0。下一步：walk-forward v1.1 对比报告（vs v1、vs −9.593% 锚）。

### walk-forward v1.1 对比报告工具实现（2026-08-11）

- 新增 `schemas/walk_forward_v1_1.json`：v1.1 walk-forward 冻结契约（frozen_binding
  指向 v1.1 候选构建器产物：提交 `1be47a1` + manifest SHA-256 `7026ebce...f0`；
  pool_survey 新增 `score_auction` 与 `concept_missing_penalty_applied` 列；
  rolling_windows 新增 `mean_score_auction` 与 `corr_auction`）。v1 契约
  `walk_forward_v1.json` 原样保留。
- 新增 `scripts/walk_forward_v1_1.py` 计算模块：复用 v1（`walk_forward.py`）撮合/
  熔断/门禁/基准函数，仅重写 `rolling_windows`（区分度扩为五分量，含竞价分）；
  v1 模块未修改。
- 新增 `scripts/run_walk_forward_v1_1_dry_run.py` 只读构建器：候选输入绑定 v1.1
  产物，输出 `walk_forward_v1_1_report_<区间>_<提交>_<时间戳>/`，audit/manifest
  模式 `walk_forward_v1_1_report`；总分按 5×0.20 加权并扣概念缺失惩罚后复算。
- 新增 `scripts/verify_walk_forward_v1_1_dry_run.py` 独立验收器：pool_survey
  `total_score` 按 5 权重 + 惩罚逐行复算、滚动窗口 `corr_auction`/`mean_score_auction`
  复算、其余撮合/熔断/门禁与 v1 验收器同口径。
- 新增 `tests/test_walk_forward_v1_1_dry_run.py`（21 项）与
  `tests/test_verify_walk_forward_v1_1_dry_run.py`（14 项，含概念缺失惩罚总分
  一致性正反用例）离线测试全部通过；全量离线 374 项通过（4 项 PostgreSQL 只读
  集成测试按设计跳过）。下一步：短区间 dry-run（20250116–20250131）→ 全区间
  dry-run → 独立验收 → 对比报告（vs v1、vs −9.593% 锚）。

### walk-forward v1.1 对比报告完成与独立验收（2026-08-11）

- 全区间 dry-run 完成（2026-08-11，干净提交 `0964aac`）：eligible 5,970 /
  top2 676 / 主交易 344 / 可成交 104 / 熔断跳过 239（69.5%）/ 母样本可成交 5,868 /
  366 交易日，数据库写入 0、`transaction_read_only=on`；运行目录
  `reports/walk_forward_v1_1_report_20250116_20260728_0964aac74c4f_20260811_131941`，
  manifest SHA-256 `cc793116...9507`。
- 独立验收器修复：`equity` 回撤复算在 `20250717` 出现 1.1e-6 舍入边界偏差
  （构建器用未舍入净值序列算回撤后 round(6)，验收器只能用已 round(6) 净值复算），
  容差从 1e-6 放宽到 1e-5（与 daily/mean 检查一致）；提交 `9fd4c8f`。
- 正式独立验收通过（2026-08-11，`scripts/verify_walk_forward_v1_1_dry_run.py`）：
  冻结提交 `1be47a1` / 报告提交 `0964aac`，7 文件逐行哈希、撮合与熔断、滚动窗口
  16、分组 24、门禁 6、audit 勾稽全部通过，数据库写入 0。
- 对比结论（`docs/WALK_FORWARD_V1_1_EVIDENCE.md`）：门禁 g1–g3 未过且相对 v1
  微幅变差（g1 −1.89% / g2 −68.44% / g3 −7.28%），仅 g4 改进（一字不可买 3→0）；
  区分度仍 ≈ 0（total_score corr −0.0096 仍为负，主题/市场仍翻转，竞价分 corr
  +0.0062 为唯一新正分量但 8 正 8 负无稳定方向）；高开硬过滤消除右尾但无增量收益，
  概念缺失惩罚不构成信息量；按 §10.4 不采纳 v1.1 特征集作为前向模拟配置，
  下一迭代候选为 D3 市场状态过滤（上行期亏损最重、下行期由正转负）或双槽机制复核。

### 小本金主板首板打板评分模型 v1.2 设计草案（市场状态过滤维度）（2026-08-11）

- 新增 `docs/FIRST_BOARD_SCORING_V1_2_DESIGN.md`：激活 V1.1-D3 先验登记项
  （2026-08-10 拍板“暂缓，作为后期候选”），变更维度为市场状态过滤（执行层
  空仓纪律）：D+1 盘前若信号日 D 收盘口径市场状态为 `up`（SH 20 日累计 ≥ 2.0%）
  当日空仓不买，主交易新增 `market_state_skip` 标记。
- 候选基线回到 v1 冻结件（`449f626`，v1.1 竞价分/概念惩罚未过门禁按 §10.4 不采纳），
  保证与 v1 唯一差异是市场状态过滤（单变量归因）；阈值沿用冻结值 2.0%，不调参。
- 跨版本机制证据：指数上行期亏损最重（v1 70.4% / v1.1 67.6% 亏损贡献），与
  “逆势首板”命名前提一致；市场状态按 D 收盘口径、D+1 9:29 决策前可观测，无穿越。
- 待拍板 V1.2-D1（过滤形态：执行层空仓 A / 候选池硬过滤 B / 只做 down C，草案推荐
  A）与 V1.2-D2（双槽 × 熔断机制复核并入只读审查）。拍板后按 §10.4 全套冻结件实现。

### walk-forward v1.2 全套冻结件实现与独立验收（2026-08-11）

- V1.2-D1=A 已拍板（执行层空仓过滤）：新契约 `schemas/walk_forward_v1_2.json`
  （`execution.market_state_skip=["up"]`、trades 输出新增 `market_state_skip`）、
  计算模块 `scripts/walk_forward_v1_2.py`（复用 v1 撮合/熔断/门禁，up 状态日生成
  `skipped_reason="market_state_up"` 空仓记录、不进入撮合、不触发熔断计数）、构建器
  `scripts/run_walk_forward_v1_2_dry_run.py`（候选基线 v1 `449f626`，按 D 收盘口径
  SH 20 日累计判定）与独立验收器 `scripts/verify_walk_forward_v1_2_dry_run.py`
  （mskip 不变量：不可成交、无 sleeve、reason 必须 `market_state_up`、与熔断互斥、
  价格字段全空）。
- 新增 42 项离线测试（`tests/test_walk_forward_v1_2_dry_run.py` 28 项 +
  `tests/test_verify_walk_forward_v1_2_dry_run.py` 14 项）：up 日跳过、range/down
  正常撮合、与熔断互斥、无 cum20 回退 v1、验收器 mskip 正反用例；全量离线回归
  416 项通过（提交 `e1e84f7`）。
- 全区间 dry-run 完成（2026-08-11，报告提交 `e1e84f7`）：eligible 6,139 / top2 614 /
  主交易 322 / 可成交 **96** / 熔断跳过 **75（23.3%）** / 市场空仓 **147 日** /
  母样本可成交 5,987 / 366 交易日；运行目录
  `reports/walk_forward_v1_2_report_20250116_20260728_e1e84f7f0f98_20260811_220757`，
  manifest SHA-256 `6fe56f1d...bc8`，数据库写入 0。
- 正式独立验收通过：7 文件逐行哈希、撮合与熔断（含 mskip）、滚动窗口 16、分组 20、
  门禁 6、audit 勾稽全部通过，数据库写入 0。
- 对比结论（`docs/WALK_FORWARD_V1_2_EVIDENCE.md`）：up 空仓移除 v1 中占比 70.4%
  的亏损来源（up 桶 50 笔 sum −1.2443），净值 0.4312 → **0.5518**、最大回撤
  −60.68% → **−44.82%**，g1（−1.08%）/g2 明显收敛；但 g1–g3 仍未过门禁、评分
  区分度仍 ≈ 0（信号层与 v1 逐字节一致），down 桶仍负；判定为有效执行层风控证据、
  不冻结真实资金配置，下一迭代转向信号侧逐特征可预测性实验。

### 小本金主板首板打板评分模型 v1.3 设计草案（信号侧单特征可预测性诊断）（2026-08-11）

- 新增 `docs/FIRST_BOARD_SCORING_V1_3_DESIGN.md`：变更维度为信号侧只读诊断
  （不改候选/评分/执行参数），回答“24 个特征里有没有任何一个存在样本外可预测性”，
  作为 v1.4 特征重构输入；候选基线沿用 v1 `449f626`，输入资产复用 v1.2 已验收的
  `pool_survey.csv.gz`（5,987 笔母样本，与 v1 逐字节一致）。
- 检验对象：19 个原始特征（17 个 post_close + 2 个 pre_open 竞价特征，D6 已回填
  `documented`）+ 4 个 v1 冻结分项分 + `total_score`（现状基准，corr −0.016，
  不参与重构候选）；每特征产出全区间 Spearman IC/z、三分位分档单调性、滚动窗口
  （W=60/H=20，16 窗）同号占比与稳定性、缺失/极值边界。
- 判定规则预登记（V1.3-D2，非样本内调参）：A 级强证据 = \|IC\| z≥2 + 同号窗 ≥60%
  （有效窗 ≥10）+ 分档单调方向一致 + 缺失率 <50%；B 级弱证据登记观察；A 级为 0
  则回到策略前提审查，不继续堆版本。
- 待拍板 V1.3-D1–D4：输入资产（v1.2 pool_survey）、判定规则阈值、三分位分档、
  竞价两特征纳入；拍板后按 §10.4 全套冻结件实现（契约 + 计算模块 + 只读构建器 +
  独立验收器 + 约 30 项测试 + 证据报告）。

### 小本金主板首板打板评分模型 v1.3 全套冻结件实现与独立验收（2026-08-11）

- 新增契约 `schemas/feature_diagnosis_v1.json`（24 特征清单 + 组 + 决策时点 +
  窗口 W=60/H=20 + 三分位 + 判定规则 A/B/无证据 + 输出列）与离线可测计算模块
  `scripts/feature_diagnosis.py`（全区间 Spearman/Pearson IC、z、三分位分档单调性、
  滚动窗口同号占比、A/B/无证据判定、行哈希）；新增只读构建器
  `scripts/run_feature_diagnosis_dry_run.py`（输入绑定 v1.2 已验收
  `pool_survey.csv.gz`，无 `--apply`、无数据库连接，输出
  `feature_ic.csv.gz` + `feature_buckets.csv.gz` + `window_ic.csv.gz` + audit/manifest）。
- 新增独立验收器 `scripts/verify_feature_diagnosis_dry_run.py`（从 pool_survey 独立
  复算 IC/分档/窗口/判定/逐行哈希，不信任清单声明）；离线测试 23 项（模块 15 +
  验收器 8）全部通过，全量回归 439 项通过（4 项 PostgreSQL 只读集成测试跳过）。
- 验收器复算口径对齐修复（提交 `f9358e6` 前）：bool 列 CSV 字符串与 bool 帧比较
  规范化；bool 特征 `0/1` 桶映射到 asc/desc 均值；非 bool 特征 desc 均值排除
  missing 桶（与模块追加 missing 前的取桶顺序一致）；业务键唯一校验移到复算对比
  之前并与复算结果交叉核对。
- 全区间 dry-run 完成（提交 `f9358e6`）：pool 19,619 / eligible 6,139 /
  mother_sample 5,987 / features 24 / **level_a 2 / level_b 6 / level_none 16** /
  交易日 365 / buckets 71 / window_ic 384；运行目录
  `reports/feature_diagnosis_v1_20250116_20260728_f9358e6f3457_20260811_225103`，
  manifest SHA-256 `c1c4ad2e...a9dcf`，数据库写入 0（只读本地资产）。
- 正式独立验收通过：feature_ic 24 / feature_buckets 71 / window_ic 384 逐行哈希、
  全区间 IC 与分档、滚动窗口、判定等级、audit 勾稽全部复算一致，数据库写入 0。
- 证据报告 `docs/FEATURE_DIAGNOSIS_V1_EVIDENCE.md` 已产出：A 级 2 =
  `max_board_height`（z −3.258、同号窗 0.875、desc 单调一致，高板档 mean −0.97%）
  与 `broad_u_concept_count`（z −2.126、同号窗 0.750、desc 单调一致，多题材档
  mean −0.89%），**方向均为负向**；B 级 6 = `ll_open_times` / `limit_amount_ratio` /
  `broken_rate` / `promotion_rate` / `score_theme` / `total_score`（基准）；
  `total_score` 再次确认无区分度（inverted_u）；竞价两特征无证据；按设计 §5，
  A 级 ≥ 1 → 起草 v1.4 特征重构，重构方向为“过热/分散风险过滤或负向权重”。
- 新增 v1.4 特征重构设计草案 `docs/FIRST_BOARD_SCORING_V1_4_DESIGN.md`
  （2026-08-11）：A 级 ≥ 1 触发；草案建议两段式形态（V1.4-D1：A 级负向风险过滤
  + 精简评分 + 竞价仅审计）、A 级负向特征硬过滤（V1.4-D2）、无证据 16 特征移出
  评分（V1.4-D3）、`ll_open_times` 离散分档复核后再议（V1.4-D4）、沿用 g1–g6
  同门禁冻结（V1.4-D5）；只动评分维度，候选池/执行参数不动；待拍板。
- v1.4 前置复核完成（2026-08-11，只读分析，登记于 v1.4 设计 §2.1）：对 24 特征
  做特征值/收益 p1/p99 截尾重算 Spearman IC，**无一方向翻转**；A 级负向信号
  `max_board_height`（−0.042→−0.046/−0.039）与 `broad_u_concept_count`
  （−0.030→−0.026/−0.025）截尾后方向量级保持，判定非单点极值驱动，可进入
  v1.4 重构候选；v1.3 证据无需修订。

### 首板评分 v1.4 候选层（风险过滤 + 中性截断）工具实现与正式独立验收（2026-08-11）

- 按设计草案落地 v1.4 候选层：A 级负向特征转为硬过滤（过热
  `max_board_height≥7` 日级全天空仓 + 分散 `broad_u_concept_count≥3` 剔除，缺失
  不填充）+ 中性截断（`amount_yi` 降序 + `ts_code` 升序，每日 ≤2，`is_signal=false`
  ——v1.3 无任何正向排名证据，本版不产出评分），只动评分维度、候选基线
  `449f626` 未动。
- 新增全套冻结件（提交 `cc18fe4`）：契约 `schemas/first_board_scoring_v1_4.json`
  + 离线可测模块 `scripts/first_board_scoring_v1_4.py`（只读、无 IO，共享 v1 模块
  未修改）+ 只读构建器 `scripts/build_first_board_scoring_v1_4_dry_run.py`（输入 v1
  候选冻结 CSV，无 `--apply`、无数据库连接）+ 独立验收器
  `scripts/verify_first_board_scoring_v1_4_dry_run.py`（独立复算过滤/截断/逐行哈希/
  audit 勾稽，不信任清单声明）；模块 13 + 验收器 8 = 21 项离线测试。
- 真实验收发现并修复哈希口径不一致（提交 `eb33675`）：5,122 行
  `max_is_top3_u_member` 空值行哈希不一致（模块空值按 NaN 哈希成 `1`、验收器按
  `""` 哈希成 `0`）；统一语义为**空/NaN 布尔 = `0`**，模块与验收器同步并新增空布尔
  哈希回归测试，全量 460 项离线测试通过（4 项 PostgreSQL 只读集成测试按设计跳过）。
- 重跑 dry-run 并正式独立验收通过（提交 `eb33675`，运行目录
  `reports/first_board_scoring_v1_4_dry_run_20250116_20260728_eb33675d18ca_20260811_234011`）：
  pool 19,619 / eligible_v1 6,139 / 过滤 2,374（过热 1,341 / 分散 1,299）/
  eligible_final 3,765 / top2 579 / 交易日 290 / 空仓日 76；manifest SHA-256
  `06f6c5d5...eae1c`；CSV 逐行哈希 / 风险过滤 / 中性截断 / 业务键唯一 / audit
  勾稽全部通过，数据库写入 0。
- 证据报告 `docs/FIRST_BOARD_SCORING_V1_4_EVIDENCE.md` 已产出：过滤移除的是
  mean −0.82% / 胜率 43.01% 的亏损档（双因重叠 mean −1.94% 最差），保留池 3,765 笔
  mean +0.58% / 胜率 46.44%（delta +0.54pp）；top2 579 笔 mean +1.06%（描述性非信号）；
  门禁预判 g1/g2 不可判定、g3 未过（p10 收敛有限）、g4/g5 通过（预判口径）；
  结论：候选层质量改善方向明确，不冻结真实资金，下一步 walk-forward v1.4 报告层
  （复用 v1.2 契约框架）实测 g1–g3。

### `stk_auction` 竞价研究层 v1 全区间 dry-run 与独立验收器

- 于干净提交 `06f202f` 完成 20250116–20260806 全区间只读 dry-run：376 个交易日、
  `auction_stock_day` 2,908,410 行 / `auction_market_day` 376 行，业务键均唯一；
  `transaction_read_only=on`、数据库写入 0。运行目录
  `reports/stk_auction_research_dry_run_20250116_20260806_06f202f6c88b_20260808_010243`，
  manifest SHA-256 `9d44e9ea...4440f`。
- 审计：输入质量断言 0 违规；数值口径复验（`amount/(price×vol)` 均值/中位数 1.0、
  `turnover_rate` 口径中位数 1.0）；全证券 2,908,410 行中 A 股近似 1,726,045；
  `gap_pct` 不可计算 921,897 行（`price`/`pre_close` 缺失或非正，多为非 A 股
  品种/停牌，仅审计）；空交易日 0。
- 新增独立验收器 `scripts/verify_stk_auction_research_dry_run.py`（绑定冻结提交与
  脚本/契约哈希）：逐行复算哈希、业务键全局唯一、决策时点字段、`gap_pct` 空值与
  `price`/`pre_close` 有效性一致、`gap_sign` 值域、`amount_rank` 数值、
  两文件按日 `symbol_count` 交叉一致、summary/audit/manifest 勾稽、权限与自引用哈希。
- 新增 `tests/test_verify_stk_auction_research_dry_run.py` 10 项测试全部通过；离线
  测试累计 223 项通过（4 项 PostgreSQL 只读集成测试按设计跳过）。
- 于干净提交 `4b1e69f` 执行正式独立验收通过：冻结提交 `06f202f`，376 日 /
  2,908,786 行 / 同数唯一业务键（`auction_stock_day` 2,908,410、
  `auction_market_day` 376）；manifest 自引用哈希复算一致（`9d44e9ea...4440f`）；
  CSV 逐行哈希、决策时点、业务不变量与跨文件 `symbol_count` 全部通过；数据库写入 0。

### `stk_auction` 竞价研究层 v1 设计草案

- 新增 `docs/STK_AUCTION_RESEARCH_V1.md`：把 9:25 盘前集合竞价原始数据加工为
  `auction_stock_day`（个股竞价指标：`gap_pct`、`auction_amount`、`volume_ratio`、
  `turnover_rate`、`amount_rank`）与 `auction_market_day`（全市场竞价概况）两个本地
  研究资产，为「小本金主板首板打板」评分模型提供竞价强弱、成交额与高开过滤字段。
- 决策时点与概念研究层一致：历史回填行 `availability_quality='unknown'`，输出默认
  `post_close_only`，禁止把历史竞价字段当作盘中事实；升级需显式授权。
- 提出三个待拍板决策点：D6（历史竞价行 `available_at` 是否按 9:26–9:29 回填）、
  D7（基于 `limit_event_normalized` 的 v2 事件衔接候选池）、D8（研究资产发布路径）。
- 新增机器契约 `schemas/stk_auction_research_v1.json` 与离线可测计算模块
  `scripts/stk_auction_research.py`（`gap_pct`、`amount_rank`、`gap_sign`、全市场
  聚合等，行哈希可从 CSV 复算）；新增只读 dry-run 构建器
  `scripts/build_stk_auction_research_dry_run.py`（无 `--apply`、只读事务、按交易日
  流式输出两个 gzip CSV + summary/audit/manifest，含数值口径与 A 股口径审计）。
- 新增 `tests/test_stk_auction_research_dry_run.py` 17 项离线测试全部通过；全量 213
  项离线测试通过（4 项 PostgreSQL 只读集成测试按设计跳过）。全区间 dry-run 与独立
  验收器按先例待执行/补齐。

## 2026-08-07

### `kpl_concept_cons` 研究层 v1 独立验收脚本固化

- 新增 `scripts/verify_kpl_concept_research_dry_run.py`：只读独立验收，无写库入口；
  从 gzip CSV 分块逐行复算行哈希、业务键与决策时点字段，不信任清单声明；环境绑定沿用
  `kpl_concept_cons` 验收器模式（冻结提交存在，且该提交下构建脚本/计算模块哈希与清单
  一致、当前脚本未漂移、契约哈希一致）。
- 验收项：产物文件 SHA-256、行数与唯一业务键（全局去重）、逐行哈希 0 差异、决策时点
  字段全行一致；`concept_day` 业务不变量（`u_market_share` 为空 ⇔
  `market_u_count=0`，`kpl_events_missing` 同义）、`concept_stock_day` 的
  `has_u/d/z` 布尔域；summary/audit 与 manifest 勾稽、0700/0600 权限、日期边界、
  manifest 自引用哈希（占位空值 + `indent=2` + 尾部换行复算）。
- 新增 `tests/test_verify_kpl_concept_research_dry_run.py` 9 项测试全部通过：合法运行
  通过；篡改 CSV、行哈希不符、重复键、决策字段违规、业务不变量违规、manifest 自引用
  哈希不符、audit 质量断言违规、状态/模式不符均被拒绝。离线测试累计 196 项通过（4 项
  PostgreSQL 只读集成测试按设计跳过）。
- 于干净提交 `e7c720b` 对
  `reports/kpl_concept_research_dry_run_20241014_20260806_cd2c8dcfee0d_20260807_234604`
  执行正式独立验收通过：冻结提交 `cd2c8dc`，442 日 / 5,797,348 行 / 同数唯一业务键，
  `concept_day` 87,291、`concept_stock_day` 4,100,070、`stock_concept_day` 1,609,987；
  manifest 自引用哈希复算一致（`7e5af18d...a3ee2c`）；CSV 逐行哈希、决策时点、业务
  不变量全部通过；数据库写入 0。

### `kpl_concept_cons` 研究层 v1 全区间 dry-run 与独立验收

- 于干净提交 `cd2c8dc` 完成 20241014–20260806 全区间只读 dry-run：442 个交易日
  （`kpl_concept_cons` 空日 20251028 无题材成分，不产生研究行）；`concept_day`
  87,291、`concept_stock_day` 4,100,070、`stock_concept_day` 1,609,987 行，业务键
  均唯一；`transaction_read_only=on`、数据库写入 0。运行目录
  `reports/kpl_concept_research_dry_run_20241014_20260806_cd2c8dcfee0d_20260807_234604`，
  manifest SHA-256 `7e5af18d...a3ee2c`。
- 独立只读验收全部通过：三份 CSV 文件 SHA-256 与 manifest 一致；行数与业务键唯一性
  一致；5,797,348 行逐行哈希重算 0 差异；全部行决策时点字段为 `post_close_only`、
  盘前/盘中资格 false、收盘后资格 true、历史可信声明 false。
- 审计口径：输入表质量断言 0 违规；`theme_mapping` 全区间去重主题词 110,554 个、按日
  与题材名匹配 2 个（`raw_kpl_list` 的 theme 标签与 `kpl_concept_cons` 题材名命名口径
  不同，仅作审计观测，不影响研究字段）；`concepts_without_u_member` 55,765；
  `members_without_event` 3,994,179。
- 尾部数据覆盖差异已按设计标记：`raw_kpl_list` 截至 20260728，题材成分覆盖至 20260806，
  故 20260729–20260806 共 7 个交易日 `kpl_events_missing=true`、`u_market_share` 为空
  （即本次空值 dtype 修复的真实触发场景）；研究层按“收盘后/未知质量”口径禁止这些字段
  用于盘中选股。
- 后续按 T3：将独立验收脚本固化为仓库资产（绑定冻结提交与脚本哈希）后，再决策研究
  资产发布路径；不接入 `run_daily.py`。

### `kpl_concept_cons` 研究层 v1 dry-run 空值 dtype 修复

- 全区间 dry-run 首日即暴露缺陷：某交易日市场无涨停事件时 `market_u_count=0`，
  `u_market_share` 整列全为 `None`，`pd.Series(...)` 推断为 `object` dtype，
  `.round(6)` 抛 `TypeError: Expected numeric dtype, got object instead`。
- 修复 `scripts/kpl_concept_research.py`：`u_market_share` 显式构造为可空 `Float64`
  序列后再四舍五入；缺失值经 `format_frame`/`_fmt` 规范化为空串，与 CSV 输出和行哈希
  口径一致（`pd.NA` → 空串）。
- 新增回归测试 `test_u_market_share_missing_when_day_has_no_market_u`：单日无市场涨停
  事件场景，旧实现下精确复现 `TypeError`；研究层测试 23 项、离线测试 187 项全部通过
  （4 项 PostgreSQL 只读集成测试按设计跳过）。
- 全区间 dry-run 重跑与独立验收按 T3 顺序执行。

### `kpl_concept_cons` 全区间只读 dry-run 与独立验收

- 2026-08-06 晚于干净提交 `f3f87ca` 完成 20241014–20260806 全区间只读 dry-run：
  443 个交易日、4,100,070 行、同数唯一业务键；空日 1 个（20251028，邻近日均有数据，
  发布前需人工复核，疑似 Tushare 该日无题材成分数据）；累计 1,633 次请求，远低于预算
  9,000；`transaction_read_only=on`、`raw_kpl_concept_cons` 保持 0 行、数据库写入 0。
- 独立验收 `scripts/verify_kpl_concept_cons_dry_run.py` 于干净提交 `92ab201` 通过：
  CSV 逐行哈希 4,100,070/4,100,070、业务键唯一与排序、`ts_code`/`con_code` 代码后缀、
  `hot_num`、分区/侧车/清单 SHA-256、0700/0600 权限、冻结请求参数与 manifest 全量勾稽
  全部通过；manifest SHA-256 为 `50d3ae1962...c914a`；数据库写入 0。
- 验收期间修复验证器两处：空分区（仅表头）不再被空 Series dtype 差异误判；环境绑定由
  “HEAD 必须等于冻结提交”放宽为“冻结提交存在于仓库且该提交下的回补工具脚本哈希与清单
  一致、当前脚本未漂移”，验证器自身修复不影响已冻结数据资产。

### `kpl_concept_cons` 发布工具链

- 按 `kpl_list` 先例新增六项发布资产：共享校验模块
  `scripts/kpl_concept_cons_publication.py`、只读发布计划
  `scripts/prepare_kpl_concept_cons_publication.py`、空目标备份
  `scripts/backup_kpl_concept_cons_target.py`、受控发布
  `scripts/publish_kpl_concept_cons.py`、按 `run_id` 回滚
  `scripts/rollback_kpl_concept_cons_publication.py` 和独立只读验收
  `sql/validate_kpl_concept_cons_publication.sql`。
- 发布语义与 `kpl_list` 一致：空区间追加、advisory 事务锁、默认完整装载后回滚、
  `--apply` 需精确目标库与行数确认；差异点：业务键 `(trade_date, ts_code, con_code)`、
  分区键 `all_concepts`、`history_quality='documented_history'`（20241014 起，发布前以
  Tushare 官方文档承诺范围复核）、`desc` 保留字列在 COPY/INSERT 中显式加引号、空日
  （20251028）分区标记为 `empty` 且运行台账 `empty_partition_count=1`。
- 9 项发布链路单元测试通过；全量 132 项通过（4 跳过）。隔离测试库演练与生产发布待执行。

### `kpl_concept_cons` 隔离测试库发布/回滚演练

- 演练库 `stock_db_kpl_concept_cons_publish_test_20260807`（保留供审计）。008 正式迁移与
  空结构验收通过（43 项约束、6 表 0 行）；过程偏差：008 的 `-v dry_run=1` 因密码输入错误
  未执行，正式迁移与验收通过后继续。
- 发布 `run_id` `7a668a4a-65a9-4ffb-8d8c-d8cf8569416d`：发布 dry-run 完整装载 4,100,070
  行后回滚；正式测试发布提交 4,100,514 条（原始 4,100,070、分区 443、运行 1）；独立只读
  验收通过（published 442 / empty 1 / 空日 20251028）。
- 回滚 dry-run 未删除；正式回滚按 `run_id` 删除 4,100,514 条，空结构验收恢复 6 表 0 行。
  生产库未触碰；生产计划与备份待演练记录提交后重新生成。

### `kpl_concept_cons` 生产发布完成

- 2026-08-07 于干净提交 `da5ad71` 重新生成生产计划与空目标备份（`run_id`
  `afc29a7e-88a0-4266-9aed-4225e99f9b55`，目标区间全 0、数据库写入 0），随后完成生产
  dry-run：完整装载 4,100,070 行后回滚，回执 `..._150516.json`（SHA-256
  `9464f69b...445e`）。
- 经单独授权正式发布：`--apply --confirm-target stock_db --confirm-rows 4100070`，提交
  4,100,514 条（原始 4,100,070、分区 443、运行 1），回执
  `reports/kpl_concept_cons_publication_stock_db_afc29a7e88a0_20260807_151907.json`
  （SHA-256 `20a5044c...0d95`）状态 `published`、`transaction_committed=true`。
- 空日分区 20251028 按设计写为 `empty`；独立只读验收按
  `docs/KPL_CONCEPT_CONS_PUBLICATION_RUNBOOK.md` §8 执行。

### `stk_auction` 回补 dry-run 工具

- 新增 `scripts/backfill_stk_auction_dry_run.py`（无 `--apply`、不写库、可续跑）与
  `docs/STK_AUCTION_BACKFILL_DESIGN.md` 设计文档，沿用 `kpl_concept_cons` 先例：
  冻结提交与脚本哈希、交易日历枚举、每日单请求、确定性 gzip 分区与 JSON 侧车、
  逐行 `source_row_hash`、续跑前重验、PostgreSQL 只读零写入门禁。
- 契约要点：业务键 `(trade_date, ts_code)`；字段为接口原值（`vol` 股、`amount` 元、
  `float_share` 万股等，无换算）；返回股票、ETF、可转债等全部证券，原始层不按代码
  前缀删减；最早非空日 `20250116`（20250102–20250115 探针确认均为空）；
  `history_quality='documented_history'`（发布前复核），历史回填发布时统一
  `availability_quality='unknown'`。
- 新增 `tests/test_stk_auction_backfill_dry_run.py` 18 项离线测试，全部通过；全量
  150 项测试通过（4 项 PostgreSQL 只读集成测试按设计跳过）。
- 新增 `scripts/verify_stk_auction_dry_run.py` 独立验收器与
  `tests/test_verify_stk_auction_dry_run.py`（9 项离线测试）：从 raw CSV 逐行复算
  哈希与代码后缀、复验数值口径，不信任侧车与清单声明并绑定冻结提交；全量 159 项
  测试通过（4 项 PostgreSQL 只读集成测试按设计跳过）。
- 2026-08-07 单日 smoke 通过（20250116 实测 6,497 行 / 2 次请求，数据库 0 写入）。
- 2026-08-07 于干净提交 `f907774` 完成 20250116–20260806 全区间只读 dry-run：376 个
  交易日、2,908,410 行、同数唯一业务键、空日 0、分区请求 378 / 会话请求 379、
  `transaction_read_only=on`、数据库写入 0；独立验收
  `scripts/verify_stk_auction_dry_run.py` 通过：CSV 逐行哈希 2,908,410/2,908,410、
  代码后缀与数值口径、权限、清单勾稽全部通过，manifest SHA-256
  `e2e26e3e...c412bc`。
- 发布流程（发布计划 → 空目标备份 → 隔离库演练 → 生产 dry-run → 正式发布）待执行。

### `stk_auction` 发布工具链

- 按 `kpl_concept_cons` 先例新增六项发布资产：共享校验模块
  `scripts/stk_auction_publication.py`、只读发布计划
  `scripts/prepare_stk_auction_publication.py`、空目标备份
  `scripts/backup_stk_auction_target.py`、受控发布 `scripts/publish_stk_auction.py`、
  按 `run_id` 回滚 `scripts/rollback_stk_auction_publication.py` 和独立只读验收
  `sql/validate_stk_auction_publication.sql`，并编写执行手册
  `docs/STK_AUCTION_PUBLICATION_RUNBOOK.md`。
- 发布语义与 `kpl_concept_cons` 一致：空区间追加、advisory 事务锁、默认完整装载后回滚、
  `--apply` 需精确目标库与行数确认；差异点：业务键 `(trade_date, ts_code)`、分区键
  `all_instruments`、本区间空日 0（`empty_partition_count=0`）、源列无保留字、字段为
  接口原值无换算、返回全部证券不按代码前缀删减。
- 新增 `tests/test_stk_auction_publication.py` 9 项发布链路离线测试，全部通过；全量
  164 项离线测试通过（4 项 PostgreSQL 只读集成测试按设计跳过）。发布流程（发布计划 →
  空目标备份 → 隔离库演练 → 生产 dry-run → 正式发布）待执行。

### `stk_auction` 隔离测试库发布/回滚演练

- 演练库 `stock_db_stk_auction_publish_test_20260807`（保留供审计）。008 迁移 dry-run 与
  正式迁移通过，空结构验收通过（43 项约束、6 表 0 行）。
- 发布 `run_id` `320b0c36-20ed-4613-b0df-ca85414dc6c3`：发布 dry-run 完整装载 2,908,410
  行后回滚；正式测试发布提交 2,908,787 条（原始 2,908,410、分区 376、运行 1）；独立只读
  验收 12/12 通过（published 376 / empty 0，manifest SHA-256 `e2e26e3e...c412bc`）。
- 回滚 dry-run 未删除；正式回滚按 `run_id` 删除 2,908,787 条，空结构验收恢复 6 表 0 行。
  生产库未触碰；生产计划与备份待演练记录提交后重新生成。

### `stk_auction` 生产发布完成

- 演练记录固化提交 `842234e` 后重新生成生产计划与空目标备份（备份
  `backups/before_stk_auction_publish_stock_db_20250116_20260806_20260807_174554/`，
  目标区间全 0、数据库写入 0），随后完成生产 dry-run：完整装载 2,908,410 行后回滚，
  回执 `..._174952.json`（SHA-256 `ef73ca1e...da2c`）。
- 经单独授权正式发布：`--apply --confirm-target stock_db --confirm-rows 2908410`，提交
  2,908,787 条（原始 2,908,410、分区 376、运行 1），回执
  `reports/stk_auction_publication_stock_db_75bcd7005d84_20260807_175802.json`
  （SHA-256 `058b15b5...8bad`），`run_id` `75bcd700-5d84-4203-a457-cb5300dc2d25`，
  状态 `published`、`transaction_committed=true`。
- 独立只读验收按 `docs/STK_AUCTION_PUBLICATION_RUNBOOK.md` §8 执行通过（raw 2,908,410 /
  分区 376 / published 376 / empty 0，12/12）。`raw_stk_auction` 正式入库，四张原始源表
  全部发布完成。

### `limit_event_normalized` v1 独立落盘验收

- 验收器环境绑定由“HEAD 必须等于冻结提交”放宽为“冻结提交存在于仓库且该提交下六项绑定
  资产哈希与清单一致、当前资产（验证器除外）未漂移”，与 `kpl_concept_cons` 验收器修复
  同款（提交 `991c941`）；验证器自身修复不影响已冻结数据资产。
- 于干净提交 `991c941` 执行 `scripts/verify_limit_event_normalized_dry_run.py` 独立验收
  通过（绑定冻结提交 `1c582f6`）：CSV 逐行哈希 248,422/248,422、冲突 91,863、
  交易日 2,078、manifest SHA-256 `f960288d...dce19`、数据库写入 0、策略写入 0。
- 结论：v1 落盘资产独立验收完成；是否接入研究流程按既定顺序（T3）另行决策。

### `kpl_concept_cons` 研究层 v1 工具

- 新增研究层设计 `docs/KPL_CONCEPT_CONS_RESEARCH_V1.md` 与机器契约
  `schemas/kpl_concept_research_v1.json`：三个输出粒度 `concept_day`（题材强度）、
  `concept_stock_day`（同题材梯队）、`stock_concept_day`（板块扩散）；事件映射沿用
  v1（`涨停`/`自然涨停`→U、`跌停`→D、`炸板`→Z），`竞价` 不构成事件。
- 新增离线可测计算模块 `scripts/kpl_concept_research.py` 与只读 dry-run 构建器
  `scripts/build_kpl_concept_research_dry_run.py`（无 `--apply`、不写库、只读事务、
  输出三份 gzip CSV + summary + audit + manifest，行哈希可从 CSV 文本复算）。
- 决策时点隔离：两输入表当前全部为 `availability_quality='unknown'`，工具断言该前提，
  所有输出 `post_close_only`、盘前/盘中资格均为 false；`lu_time`/封单字段只作事后路径
  标签。`board_streak` 按文档化规则解析 `status`（`首板`→1、`N连板`→N），不可解析置空
  并标记。
- 新增 `tests/test_kpl_concept_research_dry_run.py` 22 项离线测试全部通过；全量 186 项
  离线测试通过（4 项 PostgreSQL 只读集成测试按设计跳过）。全区间 dry-run 待执行（需
  数据库只读访问）。
- 修复两处：质量断言按表校验（`raw_kpl_concept_cons`=`documented_history`、
  `raw_kpl_list`=`availability_unknown`，均要求 `availability_quality='unknown'`）；
  构建器改为按交易日流式计算与写入（DataFrame 原生、原生 groupby 聚合、向量化行哈希），
  峰值内存约 650MB，避免全量内存驻留。

## 2026-08-06

### 开发规范草案

- 新增 `docs/DEVELOPMENT_STANDARD.md`，集中记录：状态三态与状态速览、待办与决策登记、
  变更门禁与同步清单、数据契约、模型替换基础（模型元数据清单、A→B 替换流程与冻结验收
  门禁）；同步更新 `README.md` 导航与 `docs/TECHNICAL_INDEX.md` 索引。

### `limit_event_normalized` v1 全区间只读 dry-run

- 2026-08-02 21:22–21:24 于干净提交 `1c582f6` 完成 20180102–20260728 全区间只读
  dry-run：2,078 个交易日、248,422 个规范化股票日；事件 U/D/Z 为
  144,183/50,701/53,305，未解决 233；收盘后研究资格 204,426，盘前/盘中资格 0；
  事件冲突 425、属性冲突 2；`transaction_read_only=on`、`database_rows_modified=0`。
- 独立落盘验收（`scripts/verify_limit_event_normalized_dry_run.py`）待执行；本记录仅证明
  dry-run 完成，不构成“策略或日报已使用”。

### `limit_event_normalized` v1 冲突审计与归类

- 只读复算 `conflicts.csv.gz`（91,863 行）：source_gap 91,669、event_conflict 425
  （KPL 内部标签互斥 415，其中 UNRESOLVED 233；事件类型分歧 10；金额差异 2）、
  属性冲突 2（含既知 688336.SH 重大差异样本）。
- 20260728 双源差异 7 只全部定位并归类为 ST/*ST；根因是 `limit_list_d` 不收录 ST 涨停
  （重叠窗口 KPL 单边 U 中 ST 占 98.5%，limit_list_d 收录 U 中 ST 仅 0.04%）。v1 保留
  双源原值与 `missing_authoritative_limit_list_d` 排除标记，ST 单边事件是否纳入研究
  待显式决策。

### `strategy_picks` 行数对账（只读）

- 只读查询确认当前 122,783 行、140 个交易日（20260105–20260806），与 2026-08-02 记录的
  118,108 行 / 131 日基线完全对账：新增 9 个交易日共 4,675 行（07-27:987、07-28:736、
  07-29:410、07-30:287、07-31:359、08-03:517、08-04:454、08-05:417、08-06:508）。
- 此前观察到的 2,779 行差额 = 20260727–20260731 五个交易日合计，属每日流水线按日期
  分区替换/新增的正常行为；无异常行，与 `limit_event_normalized` 工具无关
  （工具 `database_rows_modified=0`、无策略表读写路径）。

### 规范化 v1 口径决策（D1–D5）

- 2026-08-06 逐项拍板并记录：UNRESOLVED 233 行仅审计；ST 单边 20,543 行维持排除
  （`limit_list_d` 不收录 ST 涨停）；KPL 单边非 ST 306 行维持排除（302 行为科创板，
  2020–2021 `limit_list_d` 未收录 688 涨停）；事件类型分歧 10 行仅主源口径并标记；
  属性冲突 2 行主源数值 + 标记。全部维持 v1 契约现状，无需 schema 变更。

### `kpl_concept_cons` 回补 dry-run 工具

- 新增 `scripts/backfill_kpl_concept_cons_dry_run.py`（无 `--apply`、不写库、可续跑）与
  15 项单元测试；复用 `probe_limit_event_sources.py` 的只读读取器，业务键
  `(trade_date, ts_code, con_code)`，逐行 `source_row_hash`，每日 gzip 分区 + 审计侧车，
  全量 114 测通过。
- 2026-08-06 真实只读 smoke（`20241014`，预算 30）发现代码后缀校验与 API 口径不符：
  `kpl_concept_cons` 的 `ts_code` 是概念代码（`000111.KP`），成分股代码在 `con_code`
  （`600000.SH`）。已修复为 `ts_code` 校验 `\d{6}\.KP`、`con_code` 校验
  `\d{6}\.(SH|SZ|BJ)`，并将 `hot_num` 校验加固为接受缺失与整值浮点；设计文档已同步
  代码语义，测试相应更新为 17 项。
- 修复后真实只读 smoke 通过（提交 `edf837b`，工作树干净）：20241014 单日 6,287 行 /
  4 次请求，dry-run 状态 `partial`（`--max-trade-dates 1` 限制），数据库写入 0；全区间
  dry-run 与发布流程待执行。
- 新增 `scripts/verify_kpl_concept_cons_dry_run.py` 独立验收器（7 项单元测试）：从 raw
  CSV 逐行复算 `source_row_hash`，复验业务键唯一与排序、`ts_code`/`con_code` 代码后缀、
  `hot_num`、分区/侧车/清单 SHA-256、0700/0600 权限、冻结请求参数、manifest 全量勾稽与
  零写入门禁；全量测试 123 项通过（4 跳过）。

## 2026-08-02

### `limit_event_normalized` v1 双源规范化资产

- 新增机器字段契约、纯 SELECT 源查询、独立规范化器和只读 dry-run 入口；本阶段不创建
  数据库对象、不修改 `run_daily.py`、不读取或覆盖策略结果。
- 粒度固定为 `(trade_date, ts_code)`。20191128 起以 `limit_list_d` 为事件主源，KPL
  补充题材、原因、状态和封板路径；主源缺失、互斥标签和双源差异均显式保留。
- KPL `涨停/自然涨停` 兼容映射 U，`跌停/炸板` 映射 D/Z，`竞价` 仅为附加标签；9 条
  零行情占位在规范化研究中排除但不删除原始行。
- 历史两源强制 `post_close_only`，盘前/盘中资格为 false；可得时点未知的字段不得支持
  历史盘中收益声明。
- 12 项专项离线测试通过。20260728 不落盘真实只读 smoke 得到 140 个唯一事件，其中
  130 个主源事件可用于收盘后研究，10 个 KPL 单边事件仅审计；数据库写入 0。

### `limit_list_d` 生产发布

- 使用绑定干净提交 `20a797c` 的生产计划和空目标备份，发布 `run_id` 为
  `0e99c3c6-a442-4bf4-962f-fdce0ff94b09`。
- 生产 dry-run 在事务内装载原始 161,958、分区 1,615、运行 1，共 163,574 行后强制
  回滚；独立只读复核确认目标仍为空、`raw_kpl_list=578056`。
- 正式生产发布提交 163,574 行。独立只读 SQL 的 17 项检查全部通过，包括业务键、日期、
  U/D/Z、来源哈希、6/9/9 质量计数、1 个交易所回退、38 次历史重试、4,886 次分区请求、
  失败分区 0 和外来运行 0。
- 最终生产基线为 `raw_limit_list_d=161958`、`limit_list_d` 分区 1,615、运行 1、
  `raw_kpl_list=578056`。生产回滚未执行，未来如需执行必须在提交 `20a797c` 的干净目录中
  使用正式发布回执并单独授权。

### `limit_list_d` 隔离测试库完整发布与回滚演练

- 使用干净提交 `925365e` 创建专用数据库
  `stock_db_limit_list_d_publish_test_20260801`；创建前确认同名数据库不存在，生产库未写入。
- 008 迁移 dry-run、正式迁移和独立空结构验收通过：6 张表、43 项有效约束、11 个必需
  索引，初始六表全空。
- 生成只读计划和空目标备份，发布 `run_id` 为
  `76ea6884-a8a0-48da-80aa-9523c0c30256`。发布 dry-run 完整装载 163,574 行后回滚，
  独立查询确认六表仍为空。
- 正式测试发布提交运行 1、分区 1,615、原始 161,958，共 163,574 行；17 项独立只读
  验收全部通过，覆盖业务键、日期、U/D/Z、来源、6/9/9 质量计数、回退、重试和请求数。
- 回滚 dry-run 后确认 `1 / 1,615 / 161,958` 行仍完整；正式按 `run_id` 回滚后，六表
  全部恢复为 0，约束和索引保持完整。生产基线前后均为 `raw_limit_list_d=0`、
  `raw_kpl_list=578056`。
- 测试库保留供审计。下一权限边界为生产只读计划和目标备份；生产 dry-run、正式发布及
  独立验收继续分步授权。

## 2026-08-01

### `limit_list_d` 发布、验收与回滚资产（实现时未连接数据库）

- 提交 `a44d244` 新增 schema v5 专用共享验证器、发布计划、空目标备份、默认回滚发布和按 `run_id` 回滚
  工具，以及独立只读 SQL 验收资产。
- 发布来源再次离线重验 1,615 个分区、161,958 行、6/9/9 质量计数；预计发布写入总量为
  163,574 行（运行 1、分区 1,615、原始 161,958）。
- 发布计划单独冻结分区采集请求 4,886、schema v5 继承会话请求 1、交易所回退分区 1 和
  历史真实重试 38；回退分片不会误计为重试。
- 原始写入保留 U/D/Z、时间 `"0"` 和零行情占位；2019/2020 起分别写入
  `pre_documented_history` / `documented_history`，可得性统一为 `unknown`。
- 发布和回滚默认整事务回滚；正式提交分别要求精确数据库名＋161,958 行，或数据库名＋
  发布 `run_id`。独立 SQL 验收覆盖业务键、质量计数、分区回退/重试、逐日行数和外来运行。
- 新增 12 项专项离线测试；全套 85 项为 81 项通过、4 项 PostgreSQL 集成测试按设计跳过；
  本阶段没有调用数据库连接、没有生成真实计划/备份/回执，数据库修改
  0 行。下一权限边界是隔离测试库完整发布/回滚演练。

### `limit_list_d` schema v5 全区间清单完成

- 使用冻结提交 `30be30c`，从 schema v4 完整运行在新目录继承并复核全部 1,615 个分区、
  161,958 行；状态 `complete`，行数与业务键数均为 161,958。
- 本进程严格使用 1/4 次请求且 `max_attempts=1`；唯一请求为交易日历，session 新增交易日
  为 0，没有重新调用任何 U/D/Z 分区。
- 独立验收通过 161,958/161,958 行哈希、1,615/1,615 文件哈希、1,615/1,615 gzip 来源
  字节一致和侧车来源证明；U/D/Z 总计为 99,648/25,334/36,976。
- schema v5 质量计数为时间倒序 6、零时间 9、零行情占位 9；9 条占位包含此前 schema v4
  漏标的 3 条 U 类型空辅助字段记录。
- 运行目录为
  `reports/limit_list_d_backfill_dry_run_20191128_20260728_30be30c314e5/`，run_id 为
  `9ade3bf4-3c56-412a-a7a5-ecb425573a6d`；manifest / run / summary SHA-256 分别为
  `27ac8261...1d96379` / `c14eb64d...b17a221` / `56f63a07...6cd508`。
- 根目录/分区目录为 0700、3,233 个文件全部 0600；独立数据库事务为只读，
  `raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行。
- 全量 schema v5 资产已具备发布来源资格；下一阶段是实现专用发布/备份/验收/回滚工具，
  尚未授权或执行任何数据库写入。

### `limit_list_d` schema v5 20260428 真实回归

- 使用提交 `62228e6` 在新目录完成 20260428 schema v5 真实只读 smoke：状态 `complete`，
  请求严格为 4/4 次，`max_attempts=1`，没有重试。
- 取得 103 行和同数唯一业务键，U/D/Z 为 60/30/13；独立复算 103/103 行哈希一致，
  分区文件、summary 哈希及 0700/0600 权限全部通过。
- schema v5 精确计数 2 条零时间和 2 条零行情占位：D `600084.SH` 的辅助字段全为 0，
  U `603272.SH` 的 `limit_amount` 为空且其余辅助字段为 0；证明 v4 的空辅助字段漏标已修复。
- 运行目录为
  `reports/limit_list_d_backfill_dry_run_20260428_20260428_62228e673c5d/`，run_id 为
  `aa58ff07-a6ce-49bb-9a9f-0de5d0d809b9`；manifest / run / summary SHA-256 分别为
  `e7946d18...6462362` / `2e27f3bf...1ee88b` / `8eb93846...725f3b`。
- 独立数据库事务为只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`，修改 0 行。
- 提交 `e31cc0a` 修正 `--seed-run --help` 中残留的 schema v3 说明并固化本次验收；下一
  真实权限边界为从已验真的
  schema v4 完整运行继承全部 1,615 个分区，不重新请求分区数据。

### `limit_list_d` schema v4 全区间完成、审计否决与 schema v5 离线修复

- 固定提交 `4a9c727` 的 `20191128–20260728` schema v4 `--seed-run` 完成：继承并复核
  1,552 个分区、153,263 行，仅抓取剩余 63 日、8,695 行；全量 1,615 日、161,958 行，
  业务键全局唯一。
- 本进程实际请求 190/300 次：交易日历 1 次、63 日 U/D/Z 共 189 次，无重试、无新增
  交易所回退。累计分区采集请求（含继承来源）为 4,886 次。
- 独立验收通过全部分区文件哈希、161,958 个逐行哈希、业务键、日期、类型、权限和继承
  字节一致性；`manifest.json` / `run.json` / `summary.csv` SHA-256 分别为
  `94722d67...18dd6b6` / `f1fd77c3...b2ac24` / `b094d8b2...9a30f`。
- 数据库独立验收为 `transaction_read_only=on`、`raw_limit_list_d=0`、
  `raw_kpl_list=578056`，修改 0 行。
- 质量复核发现 3 条 U 类型记录的 `limit_amount` 为空而非 0，但 `close=0`、
  `pct_chg=-100` 且其余辅助行情均为 0 或空；schema v4 因要求所有辅助字段非空且为 0，
  只标记 6/9 条零行情占位。该完整运行因此被审计否决，禁止发布。
- 提交 `c7b071b` 将 schema v5 占位规则收紧为关键行情匹配、辅助行情字段逐项为 0 或空，任一辅助字段非零
  即不标记；同时只接受完整复核的 schema v4 作为继承来源。14 项专项离线测试通过，真实
  161,958 行复算得到时间倒序 6、零时间 9、零行情占位 9。
- schema v4→v5 全量临时继承演练已通过 1,615 个分区、161,958 行，并自动删除临时目录；
  未调用 Tushare、未连接数据库。下一权限边界是真实单日回归，尚未执行。

### `limit_list_d` schema v3 全区间安全失败与 schema v4

- 固定提交 `4a71dbf` 的 `20191128–20260728` 全区间只读 dry-run 完成 1,552/1,615 个
  交易日、153,263 行和同数唯一业务键；累计请求 4,700/9,000 次，已完成分区请求
  4,697 次，数据库 0 写入。
- 20250407 D 类型在长区间中正确触发交易所回退，SH/SZ/BJ 为 1,210/1,594/0；运行
  最终在 20260427 D 类型的 `last_time="0"` 上按时间门禁失败，没有落盘不完整日期。
- 失败运行的 1,552 个分区全部通过独立文件、逐行、业务键、请求、权限和源质量复核；
  `manifest.json` SHA-256 为
  `f034d7d1ea1c3662647ba4f7c8edf5a90abd6fc748c293dc43542086397f55df`。
- 经授权对 20260427 U/D/Z 各执行一次无重试诊断，严格使用 3/3 次请求；65/34/18 行中
  仅 D 的 `603959.SH` 异常：`last_time="0"`、`close=0`、`pct_chg=-100`，行情、市值、
  换手和资金字段均为零。诊断未连接数据库，清单 SHA-256 为
  `df84e7e375a69587f9db362322886563bca2b4007f3c3e171c2e322c98807920`。
- 提交 `22aadaa` 将采集契约升级为 schema v4：原样保留 `"0"` 和整行占位数据，不将
  `"0"` 解释为午夜；在分区、summary 和 manifest 中新增零时间哨兵与零行情占位计数，
  后续研究层必须排除零行情占位记录。
- 新增 `--seed-run` 安全继承：只接受 schema v3 连续前缀，复制前后重验来源配置、
  0700/0600 权限、清单/摘要/gzip、逐行哈希、业务键、分片请求和质量计数，并记录逐分区
  来源证明；不允许用新代码直接续跑旧清单。
- 真实失败资产的离线继承演练成功重验并复制 1,552 个分区、153,263 行，没有调用
  Tushare 或数据库；全套测试 73 项中 69 项通过，4 项 PostgreSQL 集成测试按设计跳过。
- 提交 `cd9bb98` 的 20260427 schema v4 单日真实回归严格使用 4/4 次请求且无重试，取得
  117 行和同数唯一键，U/D/Z 为 65/34/18；零时间哨兵、零行情占位均为 1，唯一记录为
  `603959.SH`，117/117 行哈希复算一致。
- 根目录和分区目录均为 0700、文件均为 0600；独立数据库事务为只读，
  `raw_limit_list_d=0`、`raw_kpl_list=578056`。运行清单 SHA-256 为
  `1f3bc551ac4d038421fe869267e1e10eb55ae91eaca2a6d3ede10e4ad2f1a51b`。
- 下一真实权限边界为在新目录使用 `--seed-run` 继承 1,552 个已验分区并抓取剩余 63 日；
  基础新增请求约 190 次，建议包含重试和潜在分片的硬上限为 300 次，数据库 0 写入。

## 2026-07-31

### 阶段 C `kpl_list` 全量历史 dry-run 验收

- 完成 `20180102–20260728` 全区间 dry-run：2,078 个交易日、578,056 行、578,056 个
  唯一业务键，业务键重复为 0。
- 运行目录固定为
  `reports/kpl_list_backfill_dry_run_20180102_20260728_0a8da04d16fc/`，冻结提交为
  `0a8da04`；该目录受 `.gitignore` 保护，不纳入版本库。
- 三个会话依次为：首会话 1,789 日/8,999 次请求并按预算安全结束为 `partial`；第二会话
  新增 199 日/1,013 次请求后触发 Tushare 每日 10,000 次限额并失败；额度重置后第三会话
  新增剩余 90 日/453 次请求并完成。
- 独立重验全部 2,078 个 gzip 分区、JSON 侧车、请求参数、逐行源数据、业务键、日期、
  标签和汇总 SHA-256，全部通过；汇总 SHA-256 为
  `295b795bd6e79db9adea98939d48eaeebdb38dbcf406be4719d2b5c124d9f643`。
- PostgreSQL 验收事务为只读，`raw_kpl_list=0`，数据库修改 0 行；本阶段只形成可发布的
  本地 dry-run 证据，不代表已经入库或接入正式日报。
- 三个会话记录的进程耗时合计约 5 小时 45 分；此前约 87 分钟的估算偏低，运行手册已按
  实测修正，并继续将额度等待和设备休眠时间与进程耗时分开记录。

### 阶段 C `kpl_list` 发布资产（实现时尚未执行数据库写入）

- 新增只读发布计划和空目标备份工具；计划绑定完整 dry-run、当前干净 Git 提交和发布脚本
  SHA-256，精确预计新增 578,056 条原始行、2,078 条分区日志和一条运行日志。
- 新增默认整事务回滚的发布工具；首发仅允许完全空的目标区间，提交必须同时提供
  `--apply`、精确目标库名和 578,056 行确认。
- 新增独立只读发布验收 SQL，以及默认回滚删除、提交需精确数据库和 `run_id` 确认的回滚
  工具；回滚发现区间存在其他运行数据时拒绝执行。
- 新增 `docs/KPL_LIST_PUBLICATION_RUNBOOK.md` 和离线测试。资产提交当时尚未在隔离测试库
  或生产库执行；其后续演练结果记录在下一小节。

### 阶段 C `kpl_list` 隔离测试库发布与回滚演练

- 新建 `stock_db_kpl_publish_test_20260731`，完成 008 迁移 dry-run、正式迁移和空结构
  验收；缺失表/字段/索引均为 0，43 项约束有效，6 张表均为空。
- 使用绑定提交 `3e89aee` 的测试专用计划和空目标备份，发布 `run_id`
  `0502d9b0-adda-4690-b634-31939c0da8ad`。发布 dry-run 装载并校验 578,056 条原始行、
  2,078 条分区和一条运行记录后完整回滚。
- 正式测试发布提交 580,135 条记录；独立只读 SQL 的 11 项检查全部通过，覆盖运行状态、
  日期边界、来源哈希、业务键唯一性、分区状态和行数勾稽。
- 回滚 dry-run 后再次确认已发布数据完整；正式回滚仅删除该 `run_id` 的 580,135 条记录，
  最终 6 张表恢复为空且 43 项约束继续有效。
- 演练前后生产库 `stock_db.raw_kpl_list` 均为 0。测试库保留供复核；测试权限没有扩展为
  生产写入权限，生产计划和备份须在本次文档提交后重新生成。

### 阶段 C `kpl_list` 生产发布

- 基于干净提交 `591f0df` 生成生产专用计划和空目标定向备份；计划/备份清单 SHA-256
  分别为 `129c46e9...04d37` 和 `1674a201...e118d`，目标状态六项计数均为 0。
- 生产 dry-run 完整装载并校验 578,056 条原始行、2,078 条分区和一条运行记录后强制
  回滚；独立查询确认 6 张表和目标 `run_id` 均无残留。dry-run 回执 SHA-256 为
  `801c77f4...d1410`。
- 经单独授权正式发布 run_id `5120fe37-5036-4a86-af46-f1cd60dfeb48`，提交 580,135 条
  记录；正式回执 SHA-256 为 `1dce8c53...5d6a3`。
- 独立只读 SQL 的 11 项检查全部通过：578,056 条原始行与唯一业务键、2,078 个交易日和
  已发布分区完全一致，日期范围为 `20180102–20260728`，失败分区和区间内外来运行均为 0。
- 历史可得时点仍标记未知；本次仅发布生产原始层，未改变 `run_daily.py`、正式报表或
  策略调用链。生产回滚未执行，若出现已确认异常必须再次单独授权。

### 阶段 C `limit_list_d` 初始 dry-run 资产（实现时尚未真实调用）

- 新增 `scripts/backfill_limit_list_d_dry_run.py`，从 20191128 起逐交易日完整请求
  U/D/Z；允许单类型为空，但拒绝三类全空和单类型命中 2,500 行上限。
- 为每个交易日保存确定性 gzip、JSON 侧车、请求参数 SHA、源行 SHA、类型计数和质量
  标记；续跑会重验全部既有资产，并冻结探针和运行时依赖 SHA-256。
- 校验业务键、返回日期/类型、非负金额与市值、整数计数、封板时间及先后顺序。
- 2019 年分区标记 `pre_documented_history`，2020 年起标记 `documented_history`；
  可得性统一保持 `unknown`，不得冒充当时盘中可得。
- 新增 10 项离线测试和 `docs/LIMIT_LIST_D_BACKFILL_RUNBOOK.md`。工具无 `--apply`，
  尚未调用真实接口；下一权限边界是提交后执行 20260728 单日只读 smoke。

### 阶段 C `limit_list_d` 三次失败与第四次 smoke 通过

- 固定提交 `2a9087e` 的 20260728 smoke 实际完成交易日历和 U 分区两次请求，在落盘前因
  `first_time` 不是纯 `HHMMSS` 而失败；失败 run_id 为
  `7e2f3206-2991-4457-804d-3d74bc35edfb`，证据目录保留。
- 提交 `5ca0079` 的第二次 smoke 同样只完成交易日历和 U 分区两次请求；真实观察值
  `93436` 表明 Pandas 对源列做数值推断时移除了上午时间的前导零。run_id 为
  `db184ed4-0419-4ac8-84ff-03073392f028`，仍在分区落盘前失败，证据目录保留。
- 官方契约只声明时间字段为字符串，未限定固定格式。校验现接受 5–6 位纯数字紧凑时间和
  `HH:MM:SS`；5 位值仅在校验副本中左补零，再转换为秒数比较先后，持久化文本和源行
  哈希保持源端原值。
- 新增三种表示解析和源文本原样保留测试；完整离线回归为 65 项通过、4 项按设计
  跳过。
- 前两次运行的数据库事务均为只读，`raw_limit_list_d=0`、数据库修改 0 行；修复提交后必须
  使用新目录重试，禁止续跑任一失败清单。
- 提交 `f5dea55` 的第三次 smoke 完整发出交易日历和 U/D/Z 共 4 次预算内请求，但混合
  有效/空时间使 Pandas 在掩码前执行 `int > None`；run_id 为
  `e390729b-bd27-49b2-97a7-59b0f9821dfd`，分区落盘 0、数据库写入 0。
- 第三次运行后独立只读核验确认 `transaction_read_only=on`、`raw_limit_list_d=0`，且已
  发布的 `raw_kpl_list=578056` 未变化。
- 校验改为先筛选两端时间均非空的行再比较先后，并补充混合空值回归；三个失败证据目录
  均保留且禁止续跑，该修复形成第四次调用的前置提交。
- 固定提交 `222e99f` 的第四次 smoke 已通过：run_id
  `6e5dcb8a-c19b-499f-b52a-623d9837800d`，交易日历与 U/D/Z 共 4 次请求，130 行和同数
  唯一业务键，U/D/Z 为 61/49/20。
- 独立复算 130/130 个源行哈希、文件与汇总哈希全部一致；业务键重复 0。数据库只读且
  `raw_limit_list_d=0`，已发布的 `raw_kpl_list=578056` 未变化。
- 单日 smoke 已闭环；全区间约 4,846 次请求仍需独立授权，且本阶段继续只落本地审计资产、
  不写生产库。

### 阶段 C `limit_list_d` 首次全区间运行与 schema v2

- 固定提交 `7bed822` 的全区间运行完成 95/1,615 日、`20191128–20200420`，保存
  11,614 行和同数唯一业务键后，在 20200421 因源端 `first_time > last_time` 按门禁
  失败；run_id 为 `2047f5b0-86e9-48e0-b190-be4bfa683597`，数据库 0 写入。
- 定向只读诊断确认 20200421 U 类型 59 行中有 2 行倒序：省广集团原值
  `153103/131709`，梅轮电梯原值 `143539/131138`。官方字段语义仍是首次/最后封板时间，
  因此不得交换或伪造修正值。
- dry-run 审计契约升级为 schema v2：保留源值与源行哈希，在分区侧车、summary 和
  manifest 中固化 `first_time_after_last_time_rows`，续跑时重新计算并核对。
- schema v1 失败目录和 95 个分区只作为失败证据保留；新提交必须在新目录重新执行，不能
  使用新代码续跑旧清单。

### 阶段 C 请求预算硬门禁

- 提交 `4e3a83d` 的 20200421 schema v2 smoke 数据校验完成：148 行、148 个唯一键，
  U/D/Z 为 59/4/85，源端倒序时间精确计数为 2，148/148 个行哈希可复算。
- D 类型首次请求临时失败触发自动重试，实际请求 5 次，超过用户明确授权上限 4 次；因此
  即使 manifest 为 `complete`，审计结论仍为授权合规不通过，证据目录保留但不得充当正式
  smoke 通过记录。
- `ApiReader` 新增包含重试在内的 `max_requests` 硬上限，并接入数据源探针、`kpl_list`
  与 `limit_list_d` 回补；达到预算后在下一次真实尝试之前终止。
- 新增重试预算耗尽测试，确保上限为 1 时只实际调用一次；数据库独立核验继续为 0 写入。
- 固定提交 `8ec23c1` 的 20200421 合规回归已通过：4/4 次授权请求、148 行、148 个唯一
  业务键、U/D/Z 为 59/4/85，2 行时间倒序精确计数，148/148 行哈希可复算。
- 独立数据库核验继续为只读和 0 写入；schema v2 数据质量与请求授权双门禁现已闭环，
  下一权限边界恢复为全区间本地 dry-run。

### 阶段 C `limit_list_d` 第二次全区间运行安全失败

- 固定提交 `1d83d94`、新目录执行 `20191128–20260728` 全区间只读 dry-run；完成
  1,296/1,615 个交易日、`20191128–20250403`，保存 125,764 行和同数唯一业务键。
- 运行累计 3,918/9,000 次请求，未触及硬预算；累计发现 6 条
  `first_time_after_last_time` 源记录并保持原值。
- 20250407 D 类型恰好返回接口单次上限 2,500 行，工具无法证明未截断，按门禁在该日
  落盘前失败；失败 run_id 为 `348b9e14-1801-43ae-b854-4bdee6444af5`。
- 独立数据库复核为只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`；生产数据未变化。
- 失败目录、1,296 个分区和运行/清单/汇总哈希均保留。禁止自动续跑或放宽上限；下一步
  需单独授权对 20250407 D 类型按官方支持的 SH/SZ/BJ 参数做三次诊断。
- 定向诊断在干净提交 `da7bc4f` 上严格执行 3/3 次请求且禁止重试：SH 1,210 行、
  SZ 1,594 行、BJ 0 行，合计 2,804 个唯一业务键，跨分片重复 0。
- 独立复算 2,804/2,804 个源行哈希一致，日期、D 类型和交易所代码后缀全部匹配；诊断
  未连接数据库。结果确认未分片的 2,500 行响应被截断，下一修复必须在命中上限时丢弃
  不完整响应并按 SH/SZ/BJ 重新抓取，且对每个分片继续保留全部硬门禁。
- 提交 `8521e8b` 将审计契约升级为 schema v3：未分片命中上限时丢弃该响应，SH/SZ/BJ
  三分片全部通过上限、日期、类型、代码后缀、业务键互斥和总行数门禁后才合并。
- 分区侧车新增每类型抓取模式、初始与分片行数、真实请求次数；续跑会重新勾稽 CSV 后缀
  计数和请求总数，schema v1/v2 清单被明确拒绝。
- 全套离线回归为 72 项：68 项通过、4 项 PostgreSQL 集成测试按设计跳过；下一权限边界
  是提交 `8521e8b` 的 20250407 新目录真实 smoke，禁用重试且请求硬上限 7。
- 提交 `41e7daf` 的真实 smoke 严格使用 7/7 次请求并完成 2,836 行：U/D/Z 为
  24/2,804/8，D 的 SH/SZ/BJ 为 1,210/1,594/0；2,836/2,836 行哈希、schema v3
  侧车及独立数据库只读验收全部通过。
- 独立文件权限检查发现 `partitions/` 为 0755，违反目录 0700 契约，因此该 smoke 整体
  合规不通过，证据目录保持原状且不得发布。
- 提交 `d1e29b5` 在创建分区目录后强制 0700，续跑发现权限漂移会拒绝；新增权限回归后
  全套 72 项结果不变。下一步须使用新提交、新目录再次执行 7 次硬上限 smoke。
- 提交 `52c75c3` 的新目录合规重跑完成：7/7 次无重试请求、2,836 行和同数唯一业务键，
  U/D/Z 为 24/2,804/8，D 的 SH/SZ/BJ 为 1,210/1,594/0。
- 独立复算 2,836/2,836 个行哈希、schema v3 抓取侧车和所有文件哈希一致；根目录及
  `partitions/` 均为 0700、文件均为 0600，权限修复真实验收通过。
- 独立数据库核验继续为只读，`raw_limit_list_d=0`、`raw_kpl_list=578056`。schema v3
  单日数据、授权、数据库和资产权限门禁全部闭环，下一权限边界为全区间新目录 dry-run。

## 2026-07-29

### 涨停事件数据权限与只读验证

- Tushare 积分提升至 5000 以上，并购买盘前集合竞价权限；只读验证
  `limit_list_d`、`kpl_list`、`kpl_concept_cons` 和 `stk_auction` 均可调用。
- 确认四源实际最早非空日分别为 20191128、20180102、20241014 和 20250116；不同接口
  不使用共同回补起点。
- 新增 `scripts/probe_limit_event_sources.py`，以 PostgreSQL 只读事务完成字段、业务键、
  题材分页、单位和容量检查；提交为 `7b9b1bf`，审计输出加固提交为 `8af5535`。
- 20260728 真实 dry-run 发出 15 次请求；题材 13,449 个唯一键分 5 页完整取得，五项强制
  单位检查通过，数据库 `transaction_read_only=on`、修改 0 行。
- 记录 7 只 `daily_price/kpl_list` 收盘涨停但不在 `limit_list_d` 涨停池的双向差异，后续
  规范化层不得静默覆盖来源冲突。

### 阶段 B 原始层结构迁移

- 新增迁移 `008_create_limit_event_raw_schema.sql`，设计四张原始表和两张审计控制表；纯新增、
  同名表即拒绝、支持事务 dry-run，不修改现有表。
- 新增只读结构验收 SQL、迁移前 schema-only 备份工具，以及仅允许删除全空结构的受控
  回滚 SQL。
- 新增迁移资产离线测试，验证目标表覆盖、迁移加法边界、dry-run 和回滚确认门禁。
- 更新数据字典、架构、流水线、可靠性和运行手册；新增涨停事件迁移手册和技术资产索引。
- 已创建迁移前 schema-only 备份
  `backups/before_limit_event_schema_20260729_204524/`；6 张目标表均不存在，数据库只读、
  修改 0 行，目录/文件权限、SHA-256 和 `pg_restore --list` 均验收通过。
- `008` 已在 `stock_db` 完成事务 dry-run：全部表、索引、约束和注释创建成功后回滚，
  独立查询确认 6 张目标表残留为 0。
- 经单独授权正式执行 `008`：新增 6 张空表和 11 个显式索引，不修改既有表。
- 迁移后只读验收确认 43 项约束全部有效，缺失表/字段/索引为 0，6 张表均为 0 行，
  5 项来源与发布哈希异常检查均为 0。
- 迁移后重新运行 4 项 PostgreSQL 只读集成测试并全部通过，既有 20260728 行情、估值、
  报表聚合和策略分区基线未受影响。
- 阶段 B 已闭环；尚未执行任何历史回补，正式日报调用链保持不变。

### 阶段 C `kpl_list` dry-run 初版资产（提交时未真实调用）

- 新增可续跑的 `kpl_list` 历史只读下载工具；按交易日请求五个标签，没有 `--apply`。
- 每日保存确定性 gzip、JSON 侧车、请求参数 SHA、源行 SHA 和文件 SHA；续跑前重新检查
  文件、表头、日期、标签计数和业务键。
- 默认本进程请求预算 9,000 次，将约 10,390 次基础请求拆分执行；请求预算不冒充账户全局
  剩余额度。
- 新增 9 项离线测试，覆盖全标签请求、全空拒绝、标签串分区、行哈希、文件篡改、请求参数
  篡改、配置漂移、清单续跑位置和无写库入口。
- 新增 `docs/KPL_LIST_BACKFILL_RUNBOOK.md`；该提交时尚未调用真实接口，也未写入数据库。

### 阶段 C 首次 smoke 独立验收与修复

- `846d084` 提交后执行 20180102 单日 smoke：70 行、6 次请求、数据库 0 写入。
- 独立复算发现 70/70 行源行哈希因 CSV 空值/数值文本化差异不匹配，故该次运行判定失败；
  证据目录保留且明确禁止用于发布。
- 源字段现先冻结为实际持久化文本再计算哈希，续跑会逐行复算，不再只检查哈希格式；新增
  CSV 往返稳定性和同步篡改文件 SHA 后仍能发现内容变化的测试。
- 修复提交 `017af67` 的 20180102 smoke 已通过：70 行、70 个可复算且唯一的源行哈希、
  业务键重复 0、6 次请求、数据库 0 写入；标签计数为涨停 34、炸板 11、跌停 4、自然
  涨停 21、竞价 0。分区 SHA 为 `6abb316d...e25`，汇总 SHA 为 `35f000a4...66d`。
- 修复后完整离线回归为 50 项：46 项通过，4 项 PostgreSQL 集成测试默认跳过且已在阶段 B
  后单独通过。下一权限边界是全区间 dry-run 的首个最多 9,000 次请求会话。

## 2026-07-28

### 架构与配置

- 初始化本地 Git 仓库和 `main` 分支，建立首个安全基线提交 `9e9f838`。
- 确立 `run_daily.py` 为每日正式入口，增加指定交易日参数。
- 新增 `run_backfill.py` 作为历史区间回补入口。
- 新增 `scripts/runtime.py`，统一 `.env`、数据库、Tushare、交易日和分区替换逻辑。
- 新增 `.env.example`，移除正式及归档源码中的真实凭据。
- 移除根目录旧 Bedrock 测试脚本中的 AWS 明文凭据，改用 AWS SDK 默认凭据链。

### 数据可靠性

- 日行情更新补充 `adj_factor`、`is_limit`、`up_limit`、`down_limit`。
- 股票基础信息更新保留 `symbol`。
- 财务指标改为完整字段合并，防止整期更新清空 `profit_dedt` 等字段。
- 历史财务查询按 `ann_date` 过滤，修复未来信息穿越。
- 更正龙虎榜金额单位为元；日行情成交额继续使用千元。
- BaoStock 增加 8 秒 Socket 超时、120 秒总预算和单票 100 根K线上限。
- 龙虎榜在每日入库前清除全字段完全相同的上游重复行，不合并字段存在差异的合法事件。
- 定向补齐 6 个缺失的历史 `daily_basic` 分区，以及 20260703 的 `stock_moneyflow` 和 `index_daily`；历史策略区间源数据覆盖提升为 131/131。

### 数据库迁移

- 创建并验证 1.8 GB PostgreSQL 自定义格式备份。
- 删除 `fina_indicator` 重复记录 4,074 条。
- 删除 `top_list` 全字段完全重复记录 30 条。
- 为日行情、每日估值、股票基础信息、概念、财务、涨停详情和指数行情建立 7 个并发唯一索引。
- 将备份恢复到独立测试库 `stock_db_restore_test_20260728`；17 张表、精确行数、日期范围和已知重复项均与备份时基线一致。
- 新增安全恢复演练入口和只读验收 SQL；目标库名受限，且不会自动覆盖或删除数据库。

### 报表

- 修复 30 天情绪图表的分类引用和空图问题。
- 将炸板率转换为百分比点，与涨停数采用稳定双折线展示。
- 将图表辅助数据从 `AX:AZ` 移到压缩后的 `O:Q`，总览使用范围收敛到 `A:Q`。
- 20260728 报表通过 13 个工作表渲染和公式错误扫描。
- 修复重复股票代码在基本面合并时造成的笛卡尔扩增；战法页从 712 条修正为 704 条，重复策略键从 8 个降为 0。
- 修复官方涨停价未命中后仍错误使用涨幅兜底的问题；20251101–20260728 重算 964,308 行并更新 15,023 行，20260728 涨停/连板由 73 修正为 68。
- 20260728 最终对账：战法 704 条、主力控盘 32 条，与数据库策略记录 736 条一致；连板 68、炸板 27、龙虎榜聚合 76 只均与数据库口径一致。
- 重建 20260727 策略分区为 987 条，最终报表“昨日战法验证”同步为 987 行。

### 文档与测试

- 新增架构、数据字典、流水线、运行手册、可靠性和数据库审计文档。
- 新增数据库预检、去重、唯一索引和迁移后验收 SQL。
- 新增备份/恢复演练脚本及运行时、连板、恢复目标名安全测试。
- 新增 4 个显式启用的只读 PostgreSQL 集成测试和报表源数据对账 SQL。
- 新增连板字段专用备份脚本和可 dry-run、可回滚的历史连板迁移 SQL。
- 新增历史源数据缺口的定向备份、下载校验和单事务追加工具及离线测试。
- 新增只读历史策略 dry-run：记录 Git/策略哈希并输出逐日新旧键差异；首个 20260724 样本确认数据库未被修改。
- 多日策略 dry-run 复用主力控盘历史行情缓存；缓存与原路径策略键完全一致，缓存加载后的单日计算降至约 11–17 秒。
- 完成 20260105–20260724 共 131 日全区间只读策略审计；发现历史结果混有不同生成版本，正式覆盖暂停等待策略口径决策。
- 版本化发布校验增加 dry-run 汇总勾稽、备份实际行数/表头/数据库名检查和拒绝覆盖测试；新增数据库约束加固迁移。
- 新建版本化策略表与运行日志；在原表不变的前提下发布当前策略版本 118,085 条，并通过逐日 dry-run、外键、重复键和价格完整性验收。
- 在生产库执行 `007_harden_versioned_strategy_constraints.sql`；日期格式/顺序、数量勾稽、运行版本唯一、复合外键和价格检查共 7 项约束均已验证，数据行数未变化。
- 新增只读可成交回测：以 D+1 开盘和 D+2 收盘模拟股票 T+1，排除一字涨停和无法可靠复权的公司行动，支持交易成本、每日 Top-N、轮换资金槽、MAE/MFE 与尾部风险。
- 完成 20260105–20260724 共 131 日正式可成交基线：118,085 条信号和结果文件哈希通过验收；七类现有策略全量成本后均值均为负，仅“逆势首板”进入下一轮样本外研究。
- 新增逆势首板冻结研究协议：明确小本金市场权限、题材去重、情绪/个股特征、不可买样本、前向模拟期限及尾部风险门禁；不修改正式策略。

### 暂缓事项

- 未修改“回调低吸”策略阈值。
- 未执行历史涨停详情回填。
- 未启用自动定时运行。
