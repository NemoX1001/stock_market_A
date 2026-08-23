# 趋势/主升浪 PRECHECK 研究设计（TREND_MAIN_WAVE_PRECHECK）

> 状态：**待拍板（2026-08-22）**；拍板后再写只读脚本跑全市场特征分布。
> 上级契约：`docs/TREND_MAIN_WAVE_KICKOFF.md` §6 步骤 2（在标注启动日做条件
> 特征统计，找「真启动 vs 假突破」区分度）。研究纪律见
> `docs/STRATEGY_LINES.md` §4。
> 上游产物：`docs/TREND_MAIN_WAVE_ANNOTATOR_DESIGN.md` +
> `docs/TREND_MAIN_WAVE_ANNOTATOR_EVIDENCE.md`（W1=7017 波 / 331548 锚点，
> 修复后口径）。本步只做特征区分度与候选门禁，不做完整回测（回测是步骤 3）。

## 1. 目标与边界

- 目标：在标注器输出的每个 250 日新高锚点 `t0` 上，统计**启动日收盘可观测**
  的价格/量能/结构/板块特征，回答「哪些新高锚点更容易演变为 W1 主升浪起点」。
- 样本单位 = **锚点**（breakout attempt），不是波段、不是日。
- 诚实边界：只输出特征分桶、真启动率 lift、前向收益分布与简单门禁候选；
  **不承诺收益**，不进入完整交易回测（买入次日开盘/峰值回撤离场/成本与 e1–e6
  在步骤 3 做）。
- 与打板线正交，独立新线；不改 M6 v2，只读 0 写库。

## 2. 真/假样本定义与候选池

输入为标注器修复后产物（`reports/trend_main_wave_annotator/20030101_20050101_latest/`）：

- `wave_events.csv.gz`：W1 确认波段（7017 条），每条 `t0` 是**真启动**正样本。
- `breakout_attempts.csv.gz`：全部 250 日新高锚点（331548 条），含
  `hit_target / max_dd_peak / inside_wave / wave_id`。

| 标签 | 定义 | 用途 |
|---|---|---|
| 真启动 true | `wave_events` 的 `t0`（W1 波段起点） | 正样本 |
| 假突破 false | `attempts` 中 `wave_id=""` 且 `inside_wave=False` 的锚点 | 负样本 |
| 波内 interior | `attempts` 中 `inside_wave=True` 的锚点 | 排除，不做正/负 |

候选池（用 `amount_ma20_yi` 分层，趋势线已登记非事件候选池例外）：

| 池 | 口径 | 用途 |
|---|---|---|
| P1 | `amount_ma20_yi ≥ 2亿` | **主口径**（回测池默认） |
| P2 | `amount_ma20_yi ≥ 5亿` | 敏感性（紫金式大票） |
| P3 | `amount_ma20_yi < 2亿` | 对照（小票基率） |
| P0 | 全 A | 对照 |

分析窗口：主口径 `data_start=20030101 / analysis_start=20050101`；敏感性
`analysis_start=20100101`（与 `regime_history_audit` 同窗）。

## 3. 特征集（t0 收盘可观测）

| 特征 | 定义 | 来源 | 覆盖 |
|---|---|---|---|
| `market_state` | up/range/down（20 日累计 ±2%） | `index_daily` 000001.SH | 全窗口 |
| `ret20/60/120/250` | t0 收盘相对 N 日前收盘的 `adj_close` 涨幅 | `daily_price` | 全窗口 |
| `ma20/60/120/250_bias` | `close/MA_N − 1` | `daily_price` | 全窗口 |
| `ma_align` | MA20>MA60、MA60>MA120、MA120>MA250 命中数 0–3 | `daily_price` | 全窗口 |
| `prior_base_days` | 突破前距 250 日前高的交易日数（平台长度） | `daily_price` | 全窗口 |
| `amount_ma20_yi` | 启动日 20 日均额（亿元） | `daily_price` | 全窗口 |
| `amount_ratio` | `amount_t0 / amount_ma20`（量能放大倍数） | `daily_price` | 全窗口 |
| `turnover_rate` / `volume_ratio` | 换手率 / 量比 | `daily_basic` | 1990+，早期覆盖需审计 |
| `circ_mv_yi` | 流通市值（亿元，控制市值混杂） | `daily_basic` | 1990+，早期覆盖需审计 |
| `industry_ret20/60_median` | 同行业个股 `ret20/60` 中位数（板块共振） | `tdx_industries` 静态映射 × `daily_price` | 需先审计映射覆盖率 |
| `industry_ret20_spread` | 个股 `ret20 − 行业中位数`（相对强弱，0 附近=共振同步） | 同上 | 同上 |

不纳入 v1（单独登记，后续有条件再验）：

- `stock_moneyflow` 主力净流入：仅 `20210330` 起，与全窗口错位，最多做 2021+
  敏感性。
- `fina_indicator`/`income` 业绩同比：当前仅 `20231231` 起有完整覆盖，不足支撑
  2005+ 主窗口；商品周期/业绩共振先由行业动量代理，基本面字段待盘点后再补。
- 商品价格（沪金/沪铜）：无本地数据，期货补数成本另立，不阻塞本步。

## 4. 统计口径

对每个池、每个特征：

1. 按特征分 4 档（`q25/q50/q75`，缺失单独一档）输出：
   `n_anchors / n_true / true_rate / lift`（该档 true_rate ÷ 池内 base rate）。
2. 前向收益：`fwd_ret_h = adj_close[t0+h] / adj_close[t0] − 1`，
   `h ∈ {20, 40, 60, 120}`；分档中位数/均值。这不是回测 PnL，只衡量前向弹性。
3. 区分度：top 档 vs bottom 档的 `true_rate` 比值（odds ratio），并用
   秩双列相关（rank-biserial）作排序参考；不引入 ML。
4. 门禁候选：列出单特征阈值（如 `amount_ma20_yi≥2亿`、`ret60` 中高、
   `industry_ret20_spread` 正、`ma_align≥2`）及其组合后的 `n_true / true_rate /
   median(fwd_ret_60)`，供步骤 3 选择信号，不在本步定收益门禁。

## 5. 输出

- `reports/trend_main_wave_precheck/<data_start>_<analysis_start>_<end>/`：
  `summary.json`（各池 base rate、特征分桶表、门禁候选表、数据覆盖审计）、
  `feature_bucket.csv.gz`（锚点级特征+标签，供复核）、`manifest.json`（哈希）。
- 0 写库，输出文件 0600；中文控制台摘要。

## 6. 只读与离线测试

- 复用 `scripts/trend_main_wave_annotator.py` 的
  `require_read_only / iter_stock_frames / prepare_stock_frame / build_market_state`，
  只 SELECT、0 写库。
- 新增 `scripts/trend_main_wave_precheck.py` +
  `tests/test_trend_main_wave_precheck.py`；纯函数（真/假标签、分桶统计、特征
  计算、门禁表）用合成价格序列离线测，不连库。

## 7. 待拍板决策（推荐默认）

| 编号 | 决策 | 推荐默认 | 备选 |
|---|---|---|---|
| D1 | 真/假定义 | true=W1 波段 t0；false=非重叠未确认锚点；interior 排除 | 把 `hit_target` 但回撤失败也单独切 |
| D2 | 候选池 | P1 `amount_ma20_yi≥2亿` 主口径；P2≥5亿 / P3<2亿 / P0 对照 | 直接 P2 大票 |
| D3 | 特征集 | 价格/量能/MA/行业共振为核心；moneyflow/fundamental 不进 v1 | 加 moneyflow 2021+ 敏感性 |
| D4 | 分析窗口 | 2005+ 主口径；2010+ 敏感性 | 2021+（配 moneyflow） |
| D5 | 区分度指标 | 四分位档 + true_rate lift + fwd_ret；不引入 ML | 单变量 AUC |
| D6 | 门禁边界 | 只给候选阈值与样本量，不定 e1–e6 收益门禁 | 直接跑简易回测 |

拍板后写 `scripts/trend_main_wave_precheck.py` + 离线测试，再由用户终端跑全市场
只读特征分布；随后登记 `docs/STRATEGY_LINES.md` §2 + `CHANGELOG.md` +
`docs/TECHNICAL_INDEX.md`。
