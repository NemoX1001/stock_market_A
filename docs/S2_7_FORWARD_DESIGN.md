# S2-7 前向模拟立项 设计（BC1 线：题材份额扩散 × 大单净卖压反转）（2026-08-17）

> 上级证据：`scripts/bc_combo_precheck.py` 跑批结论（2026-08-17，只读 0 写库）
> ——推荐候选 **A1+B_SHARE+C_LG_NEG** n=467 / 均值 +2.57% / PF 9.95 /
> 盈亏比 3.44 / 回撤 −7.0%；简版 A1+B_SHARE n=635 / +2.50% / PF 10.01 /
> 回撤 −7.0%。以上均为**样本内结构**，不等于可交易；前向验证是唯一兑现路径。
> 状态：工具 + 离线测试 + 记账模板就绪；**首次真实 DB 跑批待用户执行**。

## 1. 定位与动机

- 用户确认三条研究线可以组合，并按建议顺序立项 **S2-7 BC1 = A1 × B_SHARE ×
  C_LG_NEG**：在 S2-6 的 A1 强结构基础上，叠加题材生命周期的领涨题材涨停池
  份额日变化（B_SHARE）与资金流形态的大单净卖压反转（C_LG_NEG）。
- 与 M6 v2 / S2-6 A线 并行记账，互不影响；候选层统一 `board_ladder v2`，
  不另起候选池；买点/卖点沿用封口口径。
- 该线不修改任何现役策略：M6 v2 判定线/空仓规则/买卖点冻结；S2-6 A线 a1
  判定线不动，仅并行记账。

## 2. BC1 判定线语义（冻结）

| 项 | 定义 | 阈值/口径 |
|---|---|---|
| A1 | 封单强 × 题材扩散≥3 × 首封早 | 封单强=`limit_amount_ratio`≥当日 eligible 中位；首封早=`ll_first_time`≤111039.0；复用 `s2_6_daily_signal.add_a_line_markers` |
| B_SHARE | 领涨题材 `u_market_share` 日变化 | ≥ **0.0161**（全候选 `theme_lead_share_delta` median，20250116–20260728） |
| C_LG_NEG | 大单净卖压 | `lg_imb = (buy_lg_amount − sell_lg_amount) / (buy_lg_amount + sell_lg_amount)` ≤ 0 |

- 领涨题材 = 股票当日 `hot_num` 最大的题材（与 `theme_lifecycle_features` 的
  lead 选择口径一致）；`u_market_share` 由 `kpl_concept_research.concept_day_metrics`
  复算（题材内涨停数 / 当日全市场涨停数）。
- `lg_imb` 缺失或分母为 0 → 该股不进 BC1（宁缺勿错）；A1 未达成 → 不进 BC1。
- 可成交 = eligible ∧ `is_bc1` ∧ 非一字板（`one_word_t_open=False`）。
- 全环境交易（无 M6 v2 大盘 up 空仓 / 过热空仓）；`market_state` 仅记录。
- 买卖点封口：T 日 `up_limit` 涨停排队买 → T+1 开盘卖，成本 20bp；
  一字板不可买、不挂单。

## 3. 工具与记录

- `scripts/s2_7_daily_signal.py`（只读，0 写库）：复用 `m6_daily_signal` 冻结
  语义复刻与 `s2_6_daily_signal.add_a_line_markers`，追加 BC1 标记——
  `concept_share_delta_map` / `load_lg_imbalance` / `add_bc1_markers` /
  `apply_selection_bc1`（纯函数，可离线测试）。
- `scripts/s27_common.py`：信号 CSV 装载与 `bc1_signal_mask`（eligible ∧
  bc1 ∧ 非一字板）共享纯函数。
- `scripts/fill_s2_7_trades.py`（只读，0 写库）：从库预填/回填
  `s27/trades.csv`——`auction_price`=raw_stk_auction(T+1)、
  `exit_date/open_price/exit_price`=daily_price(T+1) 开盘、gross/net=
  open(T+1)/up_limit(T)−1（net 扣 20bp）；`filled` 默认=竞价≤挂单价且非一字板，
  人工列 filled/fill_reason/notes 仅填空保留；同步回填 `s27/daily_log.csv`。
- `scripts/run_s2_7_daily.py`（只读，0 写库）：每日编排——BC1 明日策略 + 9:25
  预案 + `s27/plans/next_day_<T+1>.md` 速览卡 + trades 预登记；Excel 追加
  `🎯明日策略·题材扩散·大单洗盘线`/`⏰9：25预案·题材扩散·大单洗盘线` 另存
  `reports/复盘_<T>_专业版_明日策略_BC1.xlsx`。
- `scripts/verify_s2_7_daily_signal.py`（只读，0 写库）：契约/哈希/语义 +
  数据库重算独立验收。
- 三线合并：`scripts/merge_strategy_excels.py` 把 M6/A线/BC1 合并为
  `reports/复盘_<T>_专业版_明日策略_三线.xlsx`；`run_strategy_daily_flow.py`
  一键串三线，`run_daily.py` 末尾已挂入（allow_fail）。
- 输出/模板：`s27/signals/T_YYYYMMDD.csv`、`s27/daily_log.csv`、
  `s27/trades.csv`、`s27/equity.csv`；`templates/s27_*.csv`。

## 4. 前向判据（与 M6/S2-6 一致）

1. 判定线 BC1 前向：≥40 交易日且 ≥30 笔可成交；
2. 覆盖 ≥2 个真实自然月（前向验证唯一兑现路径）；
3. 人工 9:25 竞价价记录（竞价≤挂单价 → 按挂单价买；>挂单价 → 不追价；
   一字板不挂单）；T+1 开盘价卖出记录；
4. 每 10 个回放交易日生成一次进度汇报；
5. 40 交易日 / ≥30 笔到期后按 e1–e6 复核：mean>0 / PF≥1 / 盈亏比≥1 /
   回撤≥−30% / 样本 / 日历；未过 → 否定登记并停止该线；
6. 与 M6 v2、S2-6 A线 完全并行，互不影响。

## 5. 离线校验

- `tests/test_s2_7_daily_signal.py`：8 项通过——bc1_mask 阈值/缺失语义、
  add_bc1_markers、apply_selection_bc1 一字板排除、concept_share_delta_map
  小样本口径、`load_lg_imbalance` 公式。
- `tests/test_fill_s2_7_trades.py`：13 项通过——prefill 全部分支、gross/net
  公式、BC1 特征透传、merge 保留人工列、load_all_bc1_signals 聚合、
  daily_log 回填（含空信号日 fillable/filled/exited 补 0）。
- 已修复：`load_lg_imbalance` 原缺括号导致 `buy − sell/denom` 错误，已改为
  `(buy − sell) / denom`，并加回归测试。

## 6. 运行方式

```bash
# 信号（指定真实交易日 T；默认最新交易日）
venv/bin/python scripts/s2_7_daily_signal.py --database stock_db --date 20260814
# 独立验收
venv/bin/python scripts/verify_s2_7_daily_signal.py s27/signals/T_20260814.csv --database stock_db
# 每日编排（Excel + 速览卡 + trades 预登记）
venv/bin/python scripts/run_s2_7_daily.py --database stock_db --date 20260814
# trades 预填/回填（T+1 收盘后幂等重跑）
venv/bin/python scripts/fill_s2_7_trades.py --database stock_db
# 三线一条龙（run_daily 之后；或 run_daily.py 自动挂出）
venv/bin/python scripts/run_strategy_daily_flow.py --database stock_db --date 20260814
```

每日运行细节见 `docs/S2_7_RUN_DAILY_RUNBOOK.md`。

## 7. 首次真实跑批（2026-08-17 已完成）

- 用户在终端执行
  `venv/bin/python scripts/s2_7_daily_signal.py --database stock_db --date 20260814`，
  输出：pool=61 / eligible=14 / a1=1 / bc1=0 / signals=0；
  market_state=up / max_board_height=5；`transaction_read_only=on`、写库 0 行。
- 核对唯一 A1（601609.SH 金田股份）：`theme_lead_share_delta=0.03125`（≥0.0161
  通过），`lg_imb=+0.0245`（>0，C_LG_NEG 不通过）→ 被真实过滤；首日无信号。
- 首次 `fill_s2_7_trades.py` 预填：bc1 信号=0 / trades 行=0 / 可成交=0 /
  待人工=0；空信号日 daily_log 补 `fillable/filled/exited=0`。
