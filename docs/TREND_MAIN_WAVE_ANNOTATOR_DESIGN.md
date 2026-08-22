# 主升浪标注器研究设计（TREND_MAIN_WAVE_ANNOTATOR）

> 状态：**已拍板（2026-08-20，用户按推荐 D1–D6）**；标注脚本与离线测试已实现，
> 全市场分布待用户执行连库命令后跑批。
> 上级契约：`docs/TREND_MAIN_WAVE_KICKOFF.md` §6 步骤 1（后视事件定义、候选池、
> 成本/离场口径）。研究纪律见 `docs/STRATEGY_LINES.md` §4。
> 本步只回答「主升浪是什么、有多少、长什么样」；信号与回测在后续
> MAIN_WAVE_PRECHECK / 回测步做，不在本步承诺。

## 1. 目标与边界

- 目标：用 `daily_price` 长历史把全市场「主升浪」波段**后视标注**出来，输出
  分布统计，先验证事件定义是否合理（样本数、涨幅、持续时长、最大回撤、
  启动前状态），为下一步 PRECHECK 提供「真启动 vs 假突破」母样本。
- 样本单位 = **波段**（一次主升浪），不是笔、不是日。
- 诚实边界：标注是后视的，天然存在 look-ahead；它只做事件定义验证，**不是**
  可交易信号，也**不是**收益承诺。

## 2. 数据与复权

| 项 | 口径 |
|---|---|
| 行情 | `daily_price`，字段 `ts_code/trade_date/open/high/low/close/pre_close/adj_factor/amount/pct_chg/limit_times/up_limit/down_limit` |
| 复权 | `adj_close = close × adj_factor`（仓库既有约定，`m6_daily_signal`/`s2_position_precheck` 同源） |
| 上市日 | `stock_basic.list_date`；锚点日前必须已上市（幸存者偏差过滤） |
| 大盘状态 | `index_daily` 000001.SH，20 日累计涨跌：up≥+2% / down≤−2% / 其余 range（与生产 `mom20_pct` 同阈值） |
| 成交额 | `amount` 千元，`/100000` 转亿元；`amount_ma20_yi = mean(amount[-20:]) / 100000` |
| 数据窗口 | 主口径：`data_start=20030101`，`analysis_start=20050101`（约 2 年预热保证 250 日窗口，2005+ 出锚点，覆盖 2005–08、2015–16、2018 熊）。敏感性：`analysis_start=20100101`（与 `regime_history_audit` 同窗，最保守）。可选最大历史 1990+（注意 1996 前涨跌停制度不同，先不设主口径） |

复权红线（2026-08-22 修正）：`prior high` 用 `adj_close` 的 `ffill` 序列计算，
孤立单日 `adj_factor` 缺失/非正不会污染 250 日滚动窗口；锚点当日与前向确认窗口
`[t0, t0+W]` 内任一 `adj_close` 缺失/非正 → 该锚点跳过。脚本先输出
`adj_factor` 按年覆盖审计，覆盖不足先报告再定，不做静默原始价兜底。

## 3. 候选池（待拍板，推荐「全 A 标注 + 流动性分层」）

- **标注器主口径 = 全 A**：不做市值/流动性过滤，只做 `list_date` 上市日过滤，
  避免在现象定义阶段就筛掉未来会变大票的中盘主升浪。
- 每个锚点日记录流动性/市值标签：`amount_ma20_yi`、`market`、可得的
  `daily_basic.circ_mv/10000`（亿元）；分布按 `amount_ma20_yi` 分层输出：
  `<2亿 / 2–5亿 / ≥5亿`，让分布本身回答候选池阈值。
- **后续回测候选池（暂定默认）**：`amount_ma20_yi ≥ 2亿`；若 `daily_basic`
  历史覆盖足够，再叠 `circ_mv ≥ 50亿` 做敏感性。该默认在 PRECHECK 后用证据
  上调/下调，不在本步冻结。
- 台账例外：趋势线是**非事件策略**，不沿用 board_ladder v2 候选层；此例外已登记
  `docs/STRATEGY_LINES.md` §2/§3。

## 4. 后视事件定义（主口径 W1，待拍板）

事件 = 「52 周新高突破锚 + 强趋势确认 + 峰值回撤离场」，时序推进、非重叠。

1. **锚点 t0**：`adj_close[t0] > max(adj_close[t0−250 .. t0−1])`（严格创 250 日新高，
   250 日 = 52 周）；t0 前须有 ≥250 个有效交易日。
2. **确认窗口 W**：`W=60` 个交易日（约 3 个月）。
3. **命中主升（amplitude）**：存在 `t ∈ (t0, t0+W]` 使
   `adj_close[t] / adj_close[t0] − 1 ≥ +40%`；记首个命中日为 `first_target_day`。
4. **峰值**：`peak_day = argmax(adj_close[t])`，`t ∈ (t0, t0+W]`。
5. **途中回撤（drawdown）**：`t ∈ (t0, peak_day]` 的 running-peak 回撤
   `min(adj_close[t]/peak_so_far − 1) ≥ −15%`（即期间最大回撤 ≤15%）。
6. **最短持续**：`peak_day − t0 ≥ 10` 个交易日（排除纯连板式一日直拉；可交易性
   的一字板/停牌处理在回测步再做，本步只标注）。
7. **波段终点 t_end**：`peak_day` 之后首个 `adj_close ≤ adj_close[peak_day] × (1 − 15%)`
   的交易日；若 250 个交易日内未触发，`t_end = t0+250` 并标 `exit_time_stop=true`。
8. **非重叠**：确认一个波段后，`t0 > t_end` 的新高点才可作为下一个锚点，避免同一
   主升浪被多次计数。

产物：`wave_events`（确认波段）+ `breakout_attempts`（所有 250 日新高锚点及其
60 日前向结果，含 `hit_40 / peak_ret / max_dd / canonical_wave_id`），后者供
PRECHECK 做「真启动 vs 假突破」对比。

### 敏感性定义（仅看样本数/分布，不做选择）

| 名称 | 锚点 | 窗口 | 幅度 | 回撤 | 最短 |
|---|---|---|---|---|---|
| W1 主口径 | 250 日新高 | 60 日 | +40% | ≤15% | 10 日 |
| S1 高召回 | 120 日新高 | 40 日 | +30% | ≤15% | 10 日 |
| S2 快速启动 | 250 日新高 | 20 日内 +15%，且 60 日内 +40% | +40% | ≤15% | 10 日 |
| 鲁棒网格 | {120,250} | {40,60,120} | {30,40,60}% | {10,15,20}% | 10 日（只报计数） |

## 5. 买入 / 离场 / 成本口径（暂定默认，待拍板；标注器不执行交易）

- **买入时点（暂定）**：t0 收盘信号可观测 → **次日开盘买入**，与仓库 T+1 执行
  口径一致，避免「收盘确认后当日成交」的乐观偏差。标注器只输出 t0，不回测成交。
- **离场（暂定主口径）**：`−15% 峰值回撤移动止损`（收盘触发）+ `250 交易日`
  时间止损。敏感性在回测步跑 `2.5×ATR20 移动止损`、`MA60 收盘跌破`，本步不选。
- **成本（暂定）**：**单边 15bp（进出合计 30bp）**；趋势股流动性好，可在回测步
  与 20bp（仓库小票标准）/10bp 做敏感性。标注器不涉及成本。
- 门禁口径（回测步用，暂定）：单位=波段；e1 段内净收益均值>0；e2 PF≥1；
  e3 盈亏比≥1；e4 组合等权最大回撤≥−30%；e5 波段数≥100 且前向 ≥2 自然月；
  e6 样本内 ≥3 个自然年 + 前向 ≥2 自然月。趋势线持有期中位数 ≥15 交易日、
  上限 250 交易日。

## 6. 输出与分布统计

- `reports/trend_main_wave_annotator/<data_start>_<analysis_start>_<end>/wave_events.csv.gz`：
  ts_code、t0、peak_day、
  t_end、peak_ret、ret_to_end、duration_days、max_dd_peak、amount_ma20_yi、
  market_state、pre_20d_ret、pre_60d_ret、prior_base_days、market、row_hash。
- `reports/trend_main_wave_annotator/<data_start>_<analysis_start>_<end>/breakout_attempts.csv.gz`：
  全部锚点前向结果。
- `reports/trend_main_wave_annotator/<data_start>_<analysis_start>_<end>/summary.json`：
  逐年波段数/个股数、峰值涨幅与
  持续时长的中位/四分位、最大回撤分布、启动前 20/60 日涨幅分布、`amount_ma20_yi`
  分层计数、`market_state` 分布、`adj_factor` 覆盖审计、紫金矿业（601899.SH）样例
  标注结果。
- 确定性：`row_hash`（与既有格式化口径一致）+ manifest 哈希；数据库写入 0。

## 7. 只读与离线测试

- 只读：`require_read_only` + `SET default_transaction_read_only = on`，仅 SELECT，
  输出 CSV/JSON 到 `reports/`，0 写库。
- 离线 `unittest`（`venv/bin/python -m unittest`，无 pytest）纯函数覆盖：
  `adj_close`、250 日新高锚检测、60 日前向结果（hit/peak/dd/duration）、
  峰值回撤离场、非重叠抑制、分布聚合、行哈希，以及「lookback 内孤立缺失不
  扼杀锚点」回归测试。合成价格序列测试，不连库。
- 已落地：`scripts/trend_main_wave_annotator.py` +
  `tests/test_trend_main_wave_annotator.py`（11 项离线测试通过）；只读流式处理，
  支持 `--variant w1|s1|s2|all`；默认输出按窗口隔离到
  `reports/trend_main_wave_annotator/<data_start>_<analysis_start>_<end>/`，
  离场段遇 `adj_factor` 缺失即截断，保证 `end_close/ret_to_end` 不产生 NaN。

## 8. 拍板记录（2026-08-20 已拍）

| 编号 | 决策 | 推荐默认 | 备选 |
|---|---|---|---|
| D1 | 数据窗口 | 2005+（2004 预热） | 2010+ 保守 / 1990+ 最大历史 |
| D2 | 候选池 | 全 A 标注 + 流动性分层；回测池暂定 amount_ma20≥2亿 | 直接中大盘池 |
| D3 | 事件主口径 | W1=250日新高+60日内+40%/回撤≤15%/≥10日 | S1 高召回 / S2 快速启动 |
| D4 | 买入时点 | 次日开盘 | t0 收盘 |
| D5 | 离场/成本 | −15%峰值回撤+250日时间止损；单边15bp | ATR/MA60 离场；20bp |
| D6 | 样本与门禁 | 波段≥100；e1–e6 段内口径见 §5 | 阈值另行论证 |
