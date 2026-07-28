# 数据字典

数据库：PostgreSQL。日期字段采用 `YYYYMMDD` 字符串。金额和百分比必须遵守本页口径。

## 单位速查

| 数据 | 原始单位 | 转亿元 |
|---|---:|---:|
| `daily_price.amount`、`index_daily.amount` | 千元 | `/ 100000` |
| `daily_basic.total_mv/circ_mv` | 万元 | `/ 10000` |
| `stock_moneyflow.*_amount/net_mf_amount` | 万元 | `/ 10000` |
| `top_list.amount/net_buy`、`top_list_detail` 席位金额 | 元 | `/ 100000000` |
| `pct_chg`、换手率、财务比率 | 百分数 | `9.95` 表示 `9.95%` |

## `daily_price`

主键建议：`(ts_code, trade_date)`。日增事实表，是所有价格类指标和策略的源头。

| 字段 | 类型 | 单位 | 说明 |
|---|---|---|---|
| `ts_code` | VARCHAR | — | 股票代码，如 `000001.SZ` |
| `trade_date` | VARCHAR(8) | — | 交易日期 |
| `open/high/low/close/pre_close` | NUMERIC | 元 | OHLC 与昨收 |
| `change` | NUMERIC | 元 | 收盘价变化 |
| `pct_chg` | NUMERIC | % | 涨跌幅，不是小数比例 |
| `vol` | NUMERIC | 手 | 1 手 = 100 股 |
| `amount` | NUMERIC | 千元 | `/100000` 转亿元 |
| `up_limit/down_limit` | NUMERIC | 元 | 当日涨跌停价 |
| `limit_times` | INTEGER | 次 | 自研连板数；有效 `up_limit` 为最终判定，仅缺失时按板块/ST 阈值兜底 |

## `daily_basic`

主键建议：`(ts_code, trade_date)`。

| 字段 | 单位 | 说明 |
|---|---|---|
| `close` | 元 | 冗余收盘价 |
| `turnover_rate` | % | 换手率 |
| `volume_ratio` | 倍 | 量比 |
| `pe/pe_ttm/pb` | 倍 | 静态 PE、滚动 PE、PB |
| `total_mv/circ_mv` | 万元 | 总市值、流通市值；`/10000` 转亿元 |

## `fina_indicator`

主键建议：`(ts_code, end_date)`。`ann_date` 是防止历史回溯未来数据泄漏的关键字段。

| 字段 | 单位 | 说明 |
|---|---|---|
| `end_date` | — | 报告期 |
| `ann_date` | — | 实际公告日 |
| `eps` | 元 | 每股收益 |
| `roe/gross_margin` | % | ROE、毛利率 |
| `netprofit_yoy/tr_yoy` | % | 净利和营收同比 |
| `debt_to_assets` | % | 资产负债率 |

## 龙虎榜与资金流

- `top_list`：每日上榜摘要。Tushare 可能对同一股票和原因返回多条记录，不应仅凭 `(ts_code, trade_date, reason)` 强制唯一。
- `top_list_detail`：具体营业部明细，一只股票对应多条席位记录。
- `stock_moneyflow`：大小单资金统计，建议键 `(ts_code, trade_date)`。
- `top_list` 与 `top_list_detail` 金额字段是元；`stock_moneyflow` 金额字段是万元，两套接口不能共用同一个换算常量。

## 维度、概念与产物

- `stock_basic`：股票名称、行业、地域、市场、上市日；主键 `ts_code`。
- `tdx_concepts`：股票与概念多对多映射；唯一键 `(ts_code, block_name)`。
- `limit_details`：封板时间、开板次数、量比和数据来源；唯一键 `(ts_code, trade_date)`。未知时间保存为 `NULL`，不能伪造为 09:30。
- `strategy_picks`：每日策略原始结果；唯一键 `(trade_date, strategy_name, ts_code)`，保留当时系统实际产出。
- `strategy_picks_versioned`：统一版本研究结果；业务键 `(strategy_version, trade_date, strategy_name, ts_code)`，通过 `run_id` 关联发布记录。
- `strategy_backfill_runs`：保存策略 SHA-256、发布/dry-run Git 提交、清单哈希、日期范围及新旧数量。查询版本化结果必须指定 `strategy_version` 或 `run_id`。

## 缺失值规则

- 未披露 PE、ROE、EPS 等必须保存为 `NULL`，不能填成零。
- API 返回空集不能自动解释成“当天确实为零”；核心表应保留旧数据并让任务失败。
- 报告历史财务数据时必须满足 `ann_date <= 报表日期`。
