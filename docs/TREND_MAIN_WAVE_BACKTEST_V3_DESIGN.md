# 趋势/主升浪 回测 v3 研究设计（更快 regime 离场）

> 状态：**待拍板（2026-08-23）**，按推荐默认落地。
> 上级：`docs/TREND_MAIN_WAVE_BACKTEST_V2_EVIDENCE.md`（A+B 已把 e4 从 −99.5%
> 收到 −35%~−71%，但全表仍不过 −30%；最接近 P3 −34.8% / P0 −37.0% /
> P1:label_exit:state −37.1%）、`docs/TREND_MAIN_WAVE_KICKOFF.md` §2 regime 证据。
> 本轮只动 regime 离场速度，不动开仓信号（冻结阈值）。

## 1. 目标

v2 已证明「无 regime 离场」是 v1 −99.5% 的致命伤，且更快的 `state`（20 日
动量 down）在 P1 上回撤优于慢速 `ma60` 六阶段（−56% vs −71%）。本步沿「更快」
方向继续：把指数 regime 离场从 MA60/20 日动量换成 MA20/MA10/10 日动量，检验
能否把组合回撤压进 e4（≥−30%）。若全表仍不过，直接转 C=封存整条趋势线。

## 2. 冻结口径（本轮不改）

- 信号 = 250 日新高锚 + P1（`amount_ma20_yi≥2亿`）+ 冻结阈值
  `prior_base_days≥9 × volume_ratio≥1.70 × industry_ret20_spread≤0.068 × up`
  （同 v1/v2）。
- 买入 = T+1 开盘；一字板/停牌/复权缺失不可买。
- 成本单边 15bp；一字跌停顺延 ≤5 交易日。
- 组合 = 固定总资金 1.0、每笔等权 `1/cap`、满仓跳过（记 skipped）、现金 0 收益、
  逐日 mark-to-market。
- 门禁 e1–e6 + 中位持有 ≥15 日，重点看 e4 组合回撤。

## 3. 主新增 A′：更快 regime 离场

- regime 源 = 上证指数 `000001.SH` 日线（`load_index`）。
- `down` 日集合定义（候选）：
  - **ma20（主）**：指数 `close < MA20`。
  - ma10：指数 `close < MA10`。
  - ma20s：指数 `close < MA20` 且 MA20 近 10 日斜率 ≤ 0。
  - state10：指数 10 日动量 ≤ −2%。
  - ma60：v2 主口径，保留作基线参照。
- 动作同 v2：`regime=down` 当日收盘清仓所有持仓（`regime_exit=True`），且
  `regime=down` 日不开新仓；清仓价=当日收盘、一字跌停顺延。

## 4. 离场轴（沿用 v2，聚焦 regime 差异）

- trail15（主）、trail20、label_exit。
- 依据：v2 中 `trail20`/`label_exit` 在 state 下回撤最小（−38.5%/−37.1%），
  故保留作敏感；个股级快速止损（stock close<MA20 / 更紧 ATR）留作下轮敏感性，
  不在本轮主口径展开，避免矩阵爆炸与 3.7GB 机器跑批过长。

## 5. 主口径与敏感性矩阵

| 线 | 池 | 离场 | regime | 并发 | 说明 |
|---|---|---|---|---|---|
| **主** | P1 | trail15 | **ma20** | 10 | 核心判据 |
| s1 | P1 | trail15 | ma10 | 10 | regime 更快 |
| s2 | P1 | trail15 | ma20s | 10 | regime 斜率确认 |
| s3 | P1 | trail15 | state10 | 10 | regime 10 日动量 |
| s4 | P1 | trail15 | ma60 | 10 | v2 基线参照 |
| s5 | P1 | trail20 | ma20 | 10 | 离场敏感 |
| s6 | P1 | label_exit | ma20 | 10 | 离场敏感 |
| s7 | P1 | trail15 | ma20 | 20 | 并发敏感 |
| 池对照 | P0/P3 | trail15 | ma20 | 10 | v2 最接近门槛的池 |

## 6. 已拍板决策 D-v3（推荐默认）

| 编号 | 决策 | 推荐默认 | 备选 |
|---|---|---|---|
| D-v3-1 | 主 regime | ma20（close<MA20） | ma10 / ma20s / state10 |
| D-v3-2 | state10 阈值 | 10 日动量 ≤ −2% | ≤ −1.5% |
| D-v3-3 | 离场动作 | down 当日收盘清仓 + 不开新仓 | 只清仓不拦新仓 |
| D-v3-4 | 离场轴 | trail15 主，trail20/label_exit 敏感 | 个股级快速止损 |
| D-v3-5 | 并发 | 10 主，20 敏感 | — |
| D-v3-6 | 池 | P1 主，P0/P3 参照 | P2 |
| D-v3-7 | 成功判据 | 任一线 e4≤−30% 且 e1/e2/e3/e5/e6 不劣化 | — |

## 7. 输出

- `reports/trend_main_wave_backtest_v3/<窗口>/`：`trades.csv.gz`、
  `equity_daily.csv.gz`（主口径）、`summary.json`、`manifest.json`（0600）。
- 只读 0 写库；服务端游标流式读 `daily_price`（沿用 v2 防 OOM）。

## 8. 硬停

若全表 e4 仍不过 −30%，则**直接封存整条趋势/主升浪线**（C），不再新增技术
变体；结论登记「紫金式主升浪在现有数据/口径下不可交易」。
