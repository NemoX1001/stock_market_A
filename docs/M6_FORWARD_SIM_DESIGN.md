# M6 前向模拟设计（S2-2：题材领涨 + T 日打板 → T+1 开盘卖）（2026-08-15）

> 上级契约：`docs/STRATEGY_ROADMAP.md`（M6 里程碑：≥40 交易日且 ≥30 笔可成交，
> 人工 9:25 竞价记录，g1–g6 全过 + 实际成交偏差 ≤ 阈值，≥2 个月真实日历不可加速；
> §7.2.2：前向模拟是 g6 实际成交偏差与 9:25 竞价新口径的唯一真实世界校验）、
> `docs/WALK_FORWARD_S2_2_EVIDENCE.md`（S2-2：L1 三线 e1–e6 全过，报告 `5095c78`）、
> `docs/BOARD_LADDER_SWEEP_DESIGN.md`（U3：真实 9:25 竞价价复测）、
> `docs/WALK_FORWARD_S2_DESIGN.md`（执行语义：decision_point=t_close、
> replay_assumption=t_day_up_limit_queue_fill_at_t_close、市场状态空仓 skip=["up"]）。
> 状态：设计定稿（2026-08-15，用户拍板冻结 **main × T+1 开盘卖**，L1 层）。
> 每日信号工具 `scripts/m6_daily_signal.py` 已支持 `--selection main|sel_f4`
> （默认 main=冻结线；sel_f4=题材领涨且 ll_first_time<=冻结中位 111039.0，
> S2_1 契约 `selection_layers.medians_anchor`，冻结阈值复现自
> `schemas/walk_forward_s2_1.json`）。**判定线=main，sel_f4 并行记账**
> （2026-08-15 拍板）：前向只对 main 判门禁，但 sel_f4 的 9:25 竞价/成交数据
> 逐日同录，M6 结束时若 main 通过，sel_f4 记录作为升级候选证据；若 main 失败而
> sel_f4 记录稳定，再单独评审是否以其开新版本。

## 1. 冻结配置（拍板项，M6 期间只读不改）

| 项 | 值 | 依据 |
|---|---|---|
| 选择 | 题材领涨 `theme_leader`（T 收盘可观测，无前视） | v2 冻结语义 |
| 过滤 | 过热日空仓 `max_board_height>=7` | S2 前置过滤 |
| 层 | **L1**（二板/三板仅记录不判） | S2-2 证据 |
| 买入 | T 日 `up_limit` 排队（T 收盘确认后挂单），一字板不可买 | v1.2 冻结纪律 |
| 卖出 | **T+1 开盘卖（无盘中止损）** | 用户拍板（S2-2） |
| 风控 | 双槽、成本 20bp、市场状态空仓 `skip=["up"]`、过热空仓 | S2 执行冻结 |
| 基线证据 | S2-2 全区间 dry-run（报告 `5095c78`，manifest `8ab9d6a4...1f35`）：L1 main 130 笔，+1.44%/PF 3.682/盈亏比 2.455/回撤 −8.6%，e1–e6 全过 | M6 的目标是**前向复现**这个口径 |

- M6 是**纯纸上模拟**：不涉及真实资金；每日人工记录，数据回填本地 CSV 资产，
  不写生产库、不接入 `run_daily.py` 的正式产物链。
- 选择线现状：冻结 **main**；sel_f4 是 S2-2 证据最强的替代线（PF 4.583 /
  回撤 −2.4%），**不冻结为判定线**，仅并行记账（`daily_log.signals_sel_f4` +
  `trades.csv` 每笔 `is_sel_f4` 标志），升级需 M6 结束后按证据评审。
- 与 U3 的衔接：前向记录的真实 9:25 竞价价就是 U3（真实竞价价替代 open 近似）
  需要的第一手数据；M6 结束后用前向样本复测执行口径。

## 2. 通过/失败判据（预登记，M6 期间不事后修改）

**通过（全部满足才冻结真实资金路径）**：
1. 前向日历 ≥ 2 个自然月，且回放交易日 ≥ 40（空仓日计入日历、不计入样本）。
2. 可成交 ≥ 30 笔（信号 → 9:25 竞价可买入且 T+1 开盘可卖出）。
3. 前向样本复算弹性门禁 e1–e6（与 dry-run 同阈值：mean>0 / PF>=1 / 盈亏比>=1 /
   回撤 ≥−30% / 样本 / 日历）。
4. 实际成交偏差 g6 ≤ 阈值（预登记，见 §4）：成交率偏差 ≤ 10pp、单笔价格偏差
   （|真实成交价 − 理论 up_limit|/up_limit）均值 ≤ 1%、滑点假设不破（净收益口径
   用真实成交价重算后 e1 仍 >0）。

**失败（触发即停，只能开新版本，roadmap 纪律）**：
- 前向 40 个交易日后任一 e1–e6 未过（用前向真实成交价口径重算）；
- g6 偏差超阈值（含成交率显著低于回测可成交率——说明"回测买得进、现实买不进"）；
- 连续 3 个自然月无可成交信号且无进展说明（赛道冰点，按登记簿 U 系列处理）。

## 3. 每日流程（T 收盘决策 → T+1 开盘卖出）

1. **T 收盘后（约 15:30–17:00）**：跑 `run_daily.py` 收当日涨停事件/题材数据
   （四源已发布生产表，`limit_list_d`/`kpl_list`/`kpl_concept_cons`）。
2. **生成明日策略 + 9:25 预案（一键）**：只读编排脚本
   `scripts/run_m6_daily.py`（2026-08-16 落地，运行手册
   `docs/M6_RUN_DAILY_RUNBOOK.md`）——数据新鲜度自检（四源 +
   `daily_price`/`index_daily` 有 T 日数据，缺则停）→ 信号清单
   `m6/signals/T_YYYYMMDD.csv`（`m6_daily_signal` 同源，main 判定线）→
   trades 预登记 → 复盘 Excel 追加两 sheet 另存 → `m6/plans/next_day_<T+1>.md`
   速览卡。卖出口径维持 A（买=理论挂单价 `up_limit(T)`、卖=T+1 开盘），
   9:25 竞价只作成交率/g6 校验，不做真实成交路径（2026-08-16 拍板）。
3. **T+1 09:15–09:25**：人工核对信号清单与 9:25 预案表（见 §3.5）；
   09:25 记录每只票的**真实竞价撮合价**与可买性（一字板/排队未成交 →
   记为不可成交）。
4. **T+1 开盘后**：对已成交票记录开盘价（卖出价）；未成交票记录原因。
5. **回填**：T+1 收盘后再次运行 `run_m6_daily.py`（或
   `scripts/fill_m6_trades.py`），自动把 T 信号的 `auction_price`/`open_price`/
   `gross`/`net` 从库回填；人工列（`filled`/`fill_reason`/`notes`）仅填空保留。
   周末/节假日无操作。

## 3.5 9:25 预案表（分支 → 动作 → 记录，2026-08-16 拍板）

9:25 竞价是**校验点**不是成交路径：卖出/收益口径固定为
`gross = open(T+1)/up_limit(T) − 1`（口径 A，与 S2-2 回测可比），竞价价只用于
判断成交率与 g6 偏差。`run_m6_daily` 已把下表写进复盘 Excel 的 `⏰9：25预案`
sheet 与速览卡；`fill_m6_trades` 预填时在 `notes` 自动标注对应预案提示。

| 分支（T+1 09:25 竞价后） | 动作 | 记录 |
|---|---|---|
| 市场状态 up | 空仓，不挂单 | `daily_log.market_state_up=1` |
| 过热日（最高板 ≥7） | 空仓 | `daily_log.overheat_skip=1` |
| 无信号 | 空仓，无操作 | `daily_log.signals=0` |
| 竞价价 ≤ 挂单价 且 T 非一字板 | 按挂单价买入（预填 `filled=1`） | `trades.filled=1`；`auction_price`=竞价价 |
| 竞价价 > 挂单价（跳空/一字板） | 不追价（预填 `filled=0`） | `trades.fill_reason`=开盘高于挂单价 |
| T 日一字板 | 冻结口径不可买，不挂单 | `trades.filled=0`；`fill_reason`=一字板 |
| 竞价缺失/停牌等 | 9:25 人工记录后复核 | `trades.auction_price` 待人工 |

注：Excel sheet 名用全角冒号 `⏰9：25预案`（Excel 不允许 sheet 名含半角 `:`）。

## 4. 记录表 schema（模板，下一轮落 `templates/m6_*`）

`m6/trades.csv`（每笔一行，成交与未成交都记）：

| 字段 | 说明 |
|---|---|
| signal_date | T（信号日） |
| ts_code / name | 标的 |
| layer | L1/L2/L3（仅 L1 判，其余记录） |
| theme_leader / overheat / market_state_up | 决策标志（来自信号清单） |
| up_limit | T 日涨停价（理论挂单价） |
| auction_price | T+1 09:25 真实竞价价（U3 第一手数据） |
| filled | True/False（排队可买） |
| fill_reason | 一字板不可买/排队未成/其他 |
| exit_date | T+1 |
| open_price | T+1 开盘价（卖出价） |
| gross_return / net_return | 按真实成交价 + 20bp 成本 |
| notes | 人工备注（异常/停牌/数据缺失） |

`m6/daily_log.csv`：date / signals / fillable / filled / exited / market_state /
overheat_skip / notes。

`m6/equity.csv`：与 dry-run 同构的双槽净值/回撤日线（按真实成交价回放）。

## 5. 预算与退出

- 时间预算：**≥2 个自然月真实日历**（roadmap 硬纪律，不可加速）；建议上限
  **6 个月**——到期若通过判据未满足，按 §2 失败处理或经用户拍板延长。
- 样本预算：40 个前向交易日内若可成交 <30 笔（空仓/过热/市场冰点），可继续累积
  到 6 个月上限，但每 10 个交易日向用户汇报一次进度。
- 退出纪律：触发 §2 任一失败判据即停，写 M6 证据文档 + 登记簿（失败只能开新版本，
  不原地改配置）；真实资金路径只在 M6 通过后另行评审。

## 6. 诚实边界

- M6 之前的所有结论（S2/S2_1/S2-2）都在冻结历史样本内；退出口径翻转属
  "诊断→冻结"先例，M6 是**唯一**样本外验证，重点看 e1/PF/成交率是否复现。
- 前向信号生成复用冻结工具链逻辑，但依赖 `run_daily.py` 每日数据的及时完整；
  数据缺失日按登记簿记录，不计入样本。
- 人工 9:25 记录有操作误差风险：记录表与 `stk_auction` 回填竞价价交叉核对
  （U3 数据源），发现偏差以数据库为准并在 daily_log 注明。
- 不调参、不事后挑线、冻结配置不改；M6 只做"复现检验"，不开发新信号。

## 7. 待办（下一轮）

1. ✅ `scripts/m6_daily_signal.py` + `templates/m6_*` 模板 + 数据校验器
   （2026-08-15 落地）。
2. ✅ 每日编排 `scripts/run_m6_daily.py` + 独立验收器
   `scripts/verify_run_m6_daily.py` + 9:25 预案表（2026-08-16 落地，
   20260814 空仓日冒烟通过）。
3. M6 开始后按 §2 节奏汇报（10 交易日/次）。`limit_list_d` 缺口
   （20260729–20260813）已闭合（2026-08-16 拍板方案①：回滚 0814 增量 + 整段
   20260729–20260814 重发，run `a5062328`，见
   `docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §11）。
