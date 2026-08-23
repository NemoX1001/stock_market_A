# 趋势/主升浪 最简信号 + 回测研究设计（TREND_MAIN_WAVE_BACKTEST）

> 状态：**D1–D8 已拍板（2026-08-23）**；`scripts/trend_main_wave_backtest.py`
> 与离线测试已落地，待用户终端跑全窗口只读回测。
> 上级契约：`docs/TREND_MAIN_WAVE_KICKOFF.md` §6 步骤 3（52 周新高突破 + 动量
> 过滤起步；walk-forward + 成本 + 停牌/一字板/涨跌停不可买；段内期望/回撤/
> 盈亏比门禁）。研究纪律见 `docs/STRATEGY_LINES.md` §4。
> 上游证据：`docs/TREND_MAIN_WAVE_PRECHECK_EVIDENCE.md`（P1 门禁 true_rate
> 2.42%→9.97%，lift 4.13×）。

## 1. 目标与边界

- 把 PRECHECK 候选门禁固化成**可回放信号**，按波段（不是日、不是笔）计算净收益，
  检验段内期望/回撤/盈亏比是否过趋势线门禁，并做 walk-forward 稳定性检查。
- 只读 0 写库，输出 CSV/JSON；不接生产，不改 M6 v2。
- 诚实边界：本步是「最简信号」验证，不是参数寻优；阈值先冻结为 PRECHECK 建议值，
  再用 walk-forward 证明其不是全样本过拟合。

## 2. 信号与候选池

| 项 | 口径 |
|---|---|
| 主口径候选池 | P1：`amount_ma20_yi ≥ 2亿` |
| 敏感性 | P2：`≥5亿`；P3：`<2亿`（容量/滑点单独评估）；P0 全 A 对照 |
| 锚点 | t0 收盘创 250 交易日新高（与标注器 W1 同口径，`prior high` 用 ffill） |
| 主口径过滤 | `prior_base_days ≥ 9` × `volume_ratio ≥ 1.70` × `industry_ret20_spread ≤ 0.068` × `market_state = up` |
| 对照线 | 无过滤（base 母样本）、只加 `prior_base_days`、只加 `volume_ratio`、全门禁 |

- 阈值用 PRECHECK 全样本建议的**绝对固定值**，回测期不随样本重算；这属于样本内
  选择，必须用 §6 walk-forward 验证。
- `industry_ret20_spread` 依赖 `tdx_industries` 静态映射；映射缺失的锚点该过滤
  视为不满足（跳过，不进 base 对照也要单独统计覆盖率）。

## 3. 买入口径

- 买入时点：T+1 开盘（T 收盘可观测 → 次日开盘成交，与仓库 T+1 执行口径一致）。
- 买入价：`open(T+1) × adj_factor(T+1)`；`adj_factor` 缺失/非正或 `open` 无效 →
  跳过该信号（不可买）。
- 一字板不可买：`open(T+1) ≥ up_limit(T+1) × (1 − 1%)` → 跳过。
- 停牌/无行情 → 跳过；跳过计入 `unavailable` 审计，不计入已成交波段。

## 4. 离场口径

| 线 | 规则 |
|---|---|
| 主口径 trail15 | 买入后按**收盘价 running peak** 回撤 `−15%` 触发，收盘卖出；未触发则 `250` 交易日时间止损 |
| 敏感性 trail10 / trail20 | 回撤阈值 `−10%` / `−20%` |
| 敏感性 atr20 | `2.5 × ATR20` 移动止损（收盘触发） |
| 敏感性 ma60 | 收盘跌破 MA60 卖出（趋势线常用） |
| 对照 label_exit | 标注器口径：60 日确认窗口峰值后 `−15%` 回撤离场（仅作标签对齐，非实盘离场） |

- 卖出价：触发日收盘；若触发日一字跌停（`close ≤ down_limit × (1+1%)`）不可卖，
  顺延至下一可卖日收盘，顺延上限 `5` 交易日并标记 `held_over`。
- 持仓上限：`250` 交易日；中位持有期 ≥ `15` 交易日是趋势线附加判据。
- 复权红线：买卖日 `adj_factor` 对称有效；任一侧缺失/非正 → 跳过该波段
  （沿用 U13 对称口径，禁止单侧兜底）。

## 5. 成本与收益

- 成本：**单边 15bp**（进出合计 30bp）主口径；敏感性 `10bp` / `20bp`。
- 波段净收益：`net_ret = (sell_adj / buy_adj − 1) − 2 × cost`。
- 样本单位 = 波段；一笔波段对应一次完整买入→离场。

## 6. 组合与 walk-forward

- 组合口径（供 e4 回撤）：每笔波段等额资金买入，持仓期逐日 mark-to-market，
  按当日所有持仓等权合成日收益，得到组合净值与最大回撤。
- 并发仓位：主口径不设上限（趋势信号低频）；敏感性 `max_concurrent = 10 / 20`
  观察容量约束。
- walk-forward：**扩窗 + 年度步进**。首次训练 `2005–2014`（≥10 年），从 2015 起
  每年用「截至上一年末」数据重选过滤阈值，应用到下一年，累计 out-of-sample
  波段统计；同时报全样本 by-year / 滚动 3 年一致性作描述。

## 7. 门禁（趋势线波段口径）

| 门禁 | 口径 |
|---|---|
| e1 | 波段净收益均值 > 0 |
| e2 | PF ≥ 1（盈利总额 / 亏损总额绝对值） |
| e3 | 盈亏比 ≥ 1（平均盈利 / 平均亏损绝对值） |
| e4 | 组合等权最大回撤 ≥ −30% |
| e5 | 波段数 ≥ 100，且前向 ≥ 2 真实自然月 |
| e6 | 样本内 ≥ 3 个自然年 + 前向 ≥ 2 真实自然月 |
| 附加 | 中位持有期 ≥ 15 交易日，上限 250 交易日 |

## 8. 输出与只读测试

- 输出 `reports/trend_main_wave_backtest/<窗口>/`：`trades.csv.gz`（波段级
  成交/离场/净收益/持有期/held_over）、`equity_daily.csv.gz`（组合日收益/净值）、
  `summary.json`（各线 e1–e6、by-year、walk-forward OOS 表、unavailable 审计）、
  `manifest.json`；0 写库，文件 0600。
- 新增 `scripts/trend_main_wave_backtest.py` +
  `tests/test_trend_main_wave_backtest.py`；离线用合成价格序列测试信号过滤、
  买入/离场/复权/一字板/回撤/门禁纯函数，不连库。

## 9. 已拍板决策（推荐默认）

| 编号 | 决策 | 推荐默认 | 备选 |
|---|---|---|---|
| D1 | 信号阈值 | 冻结 PRECHECK 绝对阈值（pbd≥9/vr≥1.70/spread≤0.068/up） | 池内分位动态阈值 |
| D2 | 候选池 | P1 主口径；P2/P3/P0 敏感性 | 只做 P2 大票 |
| D3 | 买入 | T+1 开盘；一字板/停牌不可买 | T 收盘 |
| D4 | 离场主口径 | −15% 收盘 running peak 回撤 + 250 日时间止损 | ATR/MA60 |
| D5 | 成本 | 单边 15bp | 10bp / 20bp |
| D6 | 组合 | 等额资金 + 逐日 mark-to-market，不设并发上限 | 并发上限 10/20 |
| D7 | 不可买卖 | 一字板顺延上限 5 日；对称 adj，缺失跳过 | 顺延不设限 |
| D8 | walk-forward | 扩窗年度步进，2015+ OOS | 固定 3 年滚动 |

已写 `scripts/trend_main_wave_backtest.py` + 离线测试，再由用户终端跑全窗口
只读回测；随后登记 `docs/STRATEGY_LINES.md` §2 + `CHANGELOG.md` +
`docs/TECHNICAL_INDEX.md`。
