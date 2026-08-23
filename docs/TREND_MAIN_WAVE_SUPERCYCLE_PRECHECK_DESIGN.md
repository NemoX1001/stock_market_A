# 趋势/主升浪 超级周期择时 PRECHECK 研究设计

> 状态：**已拍板（2026-08-23）**，按推荐默认落地。
> 上级：`docs/TREND_MAIN_WAVE_BACKTEST_V3_EVIDENCE.md`（技术信号 e4 全表不过、
> 整线封存）。本步是**新证据设计**：把入场门从「250 日新高突破常开」改为
> 「超级周期先行、突破后行、平时空仓」，验证假设是否成立，不写回测。

## 1. 目标

v1–v3 证伪的是「常开突破 + trailing/regime 离场」这条实现路径。原 thesis 里
「主升浪只出现在极少数超级周期」的直觉尚未被单独检验。本 PRECHECK 用**指数
长周期 regime**（慢变量、无 lookahead）定义超级周期窗口，检验：窗口内是否
真启动率显著更高、前向收益更好，且能覆盖大部分真主升浪。若成立 → 进 v4
带窗口门禁的回测；否则封存此路线。

## 2. 冻结口径

- 锚点全集 = `trend_main_wave_precheck` 的 `feature_bucket.csv.gz`（204333 条，
  含 `t0`、`label`(true/false/interior)、`amount_ma20_yi`、`fwd_ret_20/40/60/120`、
  `market_state` 等），不重读 `daily_price`。
- 真启动 = `label=="true"`（W1 波段起点，n=7017）。
- 池：P0 全 A / P1（amount_ma20≥2亿）主 / P2≥5亿 / P3<2亿 敏感。
- 只做 `true_rate` lift + `fwd_ret_60` 中位 + 覆盖度 + 逐年分布，不引入 ML、
  不定收益门禁。

## 3. 超级周期窗口定义（指数 000001.SH 日线，慢变量）

| 编号 | 定义 | 用途 |
|---|---|---|
| **S1（主）** | `close > MA200` 且 `MA50 > MA200`（长周期多头排列） | 主口径 |
| S2 | `close > MA200` 且 `ret250 > 0`（年度动量同向） | 敏感 |
| S3 | `MA200 斜率(20日) > 0` 且 `close > MA200` | 敏感 |
| S0 | `market_state == "up"`（20 日动量 ≥2%）连续段 | 参照（快） |

- **窗口** = 连续满足条件的交易日段，仅保留长度 ≥ 60 交易日的段（短脉冲不算）。
- 所有滚动量均为后向（只用当日及以前指数数据），**无 lookahead**。

## 4. 统计口径

- 对每个 regime，把锚点按 `t0` 是否落在任一窗口内分 `inside/outside`：
  - `n`、`true_rate`、`lift`（相对该池 base）、`median fwd_ret_60`。
- **覆盖度**：`label=="true"` 的锚点里 `t0` 落在窗口内的比例（主口径 S1）。
- **逐年分布**：每年 inside/outside 锚点数与 true_rate，观察是否把失血年份
  （2019/2021/2023/2025 等）排除在窗口外。

## 5. 通过判据（三条同时满足才进 v4 回测）

1. **覆盖度**：S1 窗口覆盖 ≥ 50% 的真启动（`label=="true"`）锚点。
2. **分离度**：S1 `inside` 的 `true_rate` 相对 `outside` lift ≥ 1.2×，且
   `inside` 的 `median fwd_ret_60` 高于 `outside`。
3. **无 lookahead**：窗口定义只用指数当日及以前数据（构造上满足）。

## 6. 输出

- `reports/trend_main_wave_supercycle_precheck/<窗口>/`：
  `feature_bucket_supercycle.csv.gz` / `summary.json` / `manifest.json`（0600）。
- 只读 0 写库；脚本 `scripts/trend_main_wave_supercycle_precheck.py` +
  `tests/test_trend_main_wave_supercycle_precheck.py`。

## 7. 下一步

- 若过判据 → 出 v4 回测设计（信号 = 冻结阈值 × t0∈S1 窗口，复用 v3 撮合/组合）。
- 若不过 → 封存「超级周期择时」路线，趋势线维持整线封存。
