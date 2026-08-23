# 趋势/主升浪 回测 v2 研究设计（regime 离场 + 并发上限）

> 状态：**A+B 已拍板（2026-08-23）**，按推荐默认落地。
> 上级：`docs/TREND_MAIN_WAVE_BACKTEST_EVIDENCE.md`（v1 最简信号 e4 组合回撤
> −99.5% 证伪）、`docs/TREND_MAIN_WAVE_KICKOFF.md` §2 regime 证据
> （`ma60` 六阶段对拍全对，`mom20_pct` 太碎不适合作熊市制度开关）。

## 1. 目标

在 v1 最简信号（冻结阈值）上叠加两项修正，重估 e4 是否回到可交易区间：
- **A regime 离场**：持有期大盘转 down 时清仓/空仓。
- **B 并发上限 + 固定资金**：限制并发仓位数，用固定总资金组合口径替代 v1
  的「每笔等额资金、不设并发上限」（后者在牛市 258 只并发时仍按全额计价，
  放大回撤口径）。

## 2. A. regime 离场

- regime 源 = 上证指数 `000001.SH` 日线（`load_index`）。
- **主口径 ma60**：`down = close < MA60 且 MA60 近 20 日斜率 ≤ 0`
  （复用 `ma60_regime` 六阶段定义）。`regime=down` 当日收盘清仓所有持仓，
  且 `regime=down` 日不开新仓。
- **敏感性 state**：用 `market_state=down`（指数 20 日动量 ≤ −2%）作 regime
  离场，观察「ma60 长均线 vs 20 日动量」的差异。
- 清仓价 = 当日收盘；一字跌停顺延 ≤5 交易日（同 v1）；清仓计入
  `regime_exit=True`。

## 3. B. 并发上限 + 固定资金

- **主口径 `max_concurrent=10`**，敏感性 20。
- 组合口径：固定总资金 1.0；每笔等权重 `1/max_concurrent`；新信号在开仓日
  若已满仓则跳过（记 `skipped`）；未占用资金计现金（0 收益）；逐日
  mark-to-market。
- 成本主口径单边 15bp（权重内计，即组合层成本 = 15bp×仓位权重）。

## 4. 主口径与敏感性

| 线 | 池 | 离场 | regime | 并发 | 说明 |
|---|---|---|---|---|---|
| **主** | P1 | trail15 | ma60 | 10 | 核心判据 |
| s1 | P1 | trail15 | ma60 | 20 | 并发敏感性 |
| s2 | P1 | trail15 | state(down) | 10 | regime 定义敏感性 |
| s3 | P1 | trail20 | ma60 | 10 | 离场敏感性 |
| s4 | P1 | label_exit | ma60 | 10 | 离场敏感性 |
| 池对照 | P2/P3/P0 | trail15 | ma60 | 10 | 候选池对照 |

## 5. 门禁与输出

- 门禁同 v1（e1–e6 + 中位持有 ≥15 日），**重点看 e4 组合回撤**。
- 输出 `reports/trend_main_wave_backtest_v2/<窗口>/`：
  `trades.csv.gz`（含 `regime_exit`/`skipped`）、`equity_daily.csv.gz`（主口径）、
  `summary.json`、`manifest.json`（0600）。
- 只读 0 写库；服务端游标流式读库（沿用 v1 修复）。

## 6. 已拍板决策 D-v2（推荐默认）

| 编号 | 决策 | 推荐默认 | 备选 |
|---|---|---|---|
| D-v2-1 | regime 定义 | ma60 六阶段 down（close<MA60 且斜率≤0） | market_state down |
| D-v2-2 | 离场动作 | regime=down 当日收盘清仓 + 不开新仓 | 只清仓不拦新仓 |
| D-v2-3 | 并发上限 | 10 | 20 |
| D-v2-4 | 组合口径 | 固定资金 1.0，每笔 1/cap 等权，满仓跳过 | 每笔固定资金（不放大） |
| D-v2-5 | 主离场 | trail15 | trail20 / label_exit |
