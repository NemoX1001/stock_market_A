# 趋势/主升浪 基本面+商品周期共振 PRECHECK 研究设计

> 状态：**已拍板（2026-08-23）并跑批完成**，按 D1–D6 落地；结论=无增量、封存，
> 见 `docs/TREND_MAIN_WAVE_FUNDAMENTAL_PRECHECK_EVIDENCE.md`。
> 上级：`docs/TREND_MAIN_WAVE_BACKTEST_V2_EVIDENCE.md`（技术分支 e4 全表不过，
> A=回补基本面/商品周期共振）、`docs/TREND_MAIN_WAVE_PRECHECK_DESIGN.md`
> （技术特征预检）。

## 1. 目标

v2 已证伪「纯价格/量能/行业共振」技术分支。本步回补原 thesis 的「业绩 + 商品
周期」维度：在 PRECHECK 技术门禁锚点上，检验「业绩共振 + 商品周期共振」能否
进一步压低假突破率。本步只做 `true_rate` lift 预检，不进入回测、不定收益门禁。

## 2. 数据（已回填，2026-08-23）

- `fina_indicator`：2017Q1 起 37 期、106724 行；点对点关键字段 `ann_date`。
- `fut_daily`：AU.SHF/CU.SHF 2010+ 各 4040 交易日（8080 行）。
- 复用 `trend_main_wave_precheck` 的 `feature_bucket.csv.gz`（技术特征 +
  true/false 标签 + `industry`），不重读 `daily_price`。

## 3. 口径 D1–D6

- **D1 业绩时点**：对每个锚点 t0，取 `ann_date ≤ t0` 的最近一期（`merge_asof`
  后向）；`ann_date` 为 NULL 的期不参与（`20250930/20251231` 已登记为遗留数据
  质量问题，另行定向修复）。
- **D2 商品时点**：对每个锚点 t0，取 `fut trade_date ≤ t0` 的最近 bar
  （`merge_asof` 后向）；AU/CU 各算 `ret20/60` 与 `close > MA60`。
- **D3 资源行业**：`industry ∈ {黄金, 小金属, 铅锌, 矿物制品, 煤炭开采,
  焦炭加工, 石油开采, 石油加工, 石油贸易, 普钢, 特种钢, 钢加工}`，由
  `feature_bucket` 的 `industry` 列直接判定。
- **D4 窗口**：主口径 2019+（`--min-t0 20190101`）；敏感性放开到 2017-04
  （财务最早 `ann_date`）观察缺失档。
- **D5 池与统计**：P1 主 / P2≥5亿、P3<2亿、P0 全 A 敏感；分档 `true_rate`
  lift + `fwd_ret_60` 中位；不引入 ML、不定收益门禁。
- **D6 输出**：`reports/trend_main_wave_fundamental_precheck/<窗口>/` 的
  `feature_bucket_fund.csv.gz` / `summary.json` / `manifest.json`，0 写库、0600。

## 4. 特征

- 业绩：`fund_netprofit_yoy`、`fund_tr_yoy`、`fund_roe`、`fund_age_days`
  （t0 − ann_date 天数）、`fund_end_date`/`fund_ann_date`（溯源）。
- 商品：`au_ret20/60`、`cu_ret20/60`、`au_ma60_up`、`cu_ma60_up`、
  `commodity_up`（金或铜任一 MA60 上方）。
- 板块：`is_resource`、`resource_commodity_up`（`is_resource × commodity_up`
  交互）。

## 5. 结论口径（下一步）

若「业绩加速 / 商品周期 up × 资源板块」能把 P1 真启动率显著抬高且
`fwd_ret_60` 不衰减，则进入路线图步骤 4（信号叠加后回测）；否则诚实登记
基本面分支在现有数据下无增量，转向更快 regime 离场或封存技术分支。
