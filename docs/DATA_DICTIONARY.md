# 数据字典

数据库：PostgreSQL。日期字段采用 `YYYYMMDD` 字符串。金额和百分比必须遵守本页口径。

## 单位速查

| 数据 | 原始单位 | 转亿元 |
|---|---:|---:|
| `daily_price.amount`、`index_daily.amount` | 千元 | `/ 100000` |
| `daily_basic.total_mv/circ_mv` | 万元 | `/ 10000` |
| `stock_moneyflow.*_amount/net_mf_amount` | 万元 | `/ 10000` |
| `top_list.amount/net_buy`、`top_list_detail` 席位金额 | 元 | `/ 100000000` |
| `raw_limit_list_d.amount/float_mv` | 元 | `/ 100000000` |
| `raw_kpl_list.amount/free_float` | 元 | `/ 100000000` |
| `raw_stk_auction.amount` | 元 | `/ 100000000` |
| `raw_stk_auction.vol` | 股 | `/ 100` 转手 |
| `raw_stk_auction.float_share` | 万股 | `* 10000` 转股 |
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

## 涨停事件研究原始层（阶段 B 已部署、当前为空）

以下结构已通过 `008` 建立并完成只读空结构验收，尚未写入历史数据。原始层不覆盖
`daily_price`、`limit_details` 或正式策略表。

### 公共溯源字段

四张 `raw_*` 表均包含：

| 字段 | 类型 | 说明 |
|---|---|---|
| `ingest_run_id` | UUID | 关联 `limit_event_ingest_runs.run_id` |
| `fetched_at` | TIMESTAMPTZ | 本项目真实取得响应的时刻 |
| `available_at` | TIMESTAMPTZ | 有证据支持的数据可用时刻；未知为 `NULL` |
| `availability_quality` | VARCHAR | `observed/documented/inferred/unknown` |
| `history_quality` | VARCHAR | `observed_forward/documented_history/pre_documented_history/availability_unknown` |
| `source_endpoint` | VARCHAR | 固定为对应 Tushare 接口名 |
| `source_row_hash` | CHAR(64) | 规范化源业务字段的 SHA-256 |
| `created_at/updated_at` | TIMESTAMPTZ | 首次创建与最近原子替换时刻 |

历史回补在无法证明当时发布时间时必须使用 `availability_unknown`，不能因为今天能查询到
数据就改写为 `observed_forward`。

### `raw_limit_list_d`

业务键：`(trade_date, ts_code, limit)`；`limit` 为 `U`（涨停）、`D`（跌停）或
`Z`（炸板）。主要源字段包括收盘价、涨跌幅、成交额、封单额、流通/总市值、换手率、
封板资金、首次/最后封板时间、开板次数和连板统计。

- 已实测 `amount` 与 `float_mv` 为元；
- `pct_chg`、`turnover_ratio` 为百分数；
- `limit_amount`、`fd_amount` 等未完成逐字段跨源量纲验收前只在原始层保留，不进入策略换算。
- 官方文档把 `last_time` 定义为最后封板时间，但历史源数据存在封板时间 `"0"`，并伴随
  `close=0`、`pct_chg=-100`，辅助行情/市值/换手/资金字段逐项为 0 或空。原始层必须
  保留 `"0"`、空文本和源行哈希，不能解释为 `00:00:00`；schema v5 分区质量计数使用
  `zero_time_sentinel_rows` 与 `zero_market_placeholder_rows`，研究层必须排除后一类记录。
  零行情占位要求 `close=0`、`pct_chg=-100`，且 `amount/limit_amount/float_mv/total_mv/`
  `turnover_ratio/fd_amount` 每项为 0 或空；任一辅助字段非零均不标记。

### `raw_kpl_list`

业务键：`(trade_date, ts_code, tag)`。保存涨停、炸板、跌停、自然涨停和竞价标签的原始
榜单字段。同一股票可因不同 `tag` 合法出现多次。

- 已实测 `amount` 为元；
- `free_float` 与 `daily_basic.circ_mv` 同为元量级但定义不同，前者是实际自由流通市值，
  禁止互相替代；
- `bid_amount`、`limit_order`、`lu_limit_order`、`lu_bid_vol` 在进一步量纲验收前不做推导。

### `raw_kpl_concept_cons`

业务键：`(trade_date, ts_code, con_code)`。其中 `ts_code` 是题材代码，`con_code` 是证券
代码；`desc` 保留源端题材描述。股票—题材是多对多关系，全市场统计必须先按股票去重。

### `raw_stk_auction`

业务键：`(trade_date, ts_code)`。接口返回股票、ETF、可转债等全部证券，原始层不按代码
前缀删减。

| 字段 | 单位 | 已验证口径 |
|---|---|---|
| `price/pre_close` | 元 | 价格 |
| `vol` | 股 | `amount / (price * vol)` 实测中位数为 1 |
| `amount` | 元 | 竞价成交额 |
| `turnover_rate` | % | 百分数 |
| `float_share` | 万股 | 与 `vol / (float_share*10000) * 100` 对账通过 |
| `volume_ratio` | 倍 | 量比 |

最终集合竞价结果约在 9:26–9:29 可用。使用这些字段做决策时，成交模型必须从 9:30 连续
竞价开始，不能宣称以同一次 9:25 集合竞价价格成交。

### `limit_event_normalized` v1（本地研究资产）

当前不是数据库表。只读 dry-run 将 `raw_limit_list_d` 和 `raw_kpl_list` 聚合为
`(trade_date, ts_code)` 唯一粒度，并输出本地 `normalized.csv.gz`。

| 字段组 | 说明 |
|---|---|
| `event_type/primary_source` | U/D/Z 主事实及其来源；20191128 起以 `limit_list_d` 为准 |
| `source_presence/source_gap` | 双源、主源单边或 KPL 单边，不把缺失静默当作一致 |
| `event_conflict/attribute_conflict` | 事件分类冲突与涨幅/成交额重大差异分开标记 |
| `research_eligible_post_close` | 是否通过占位、主源覆盖和内部冲突门禁 |
| `eligible_pre_open/eligible_intraday` | 当前历史数据固定为 false |
| `pit_safe_historical_claim` | 只有真实 `observed_forward` 主源才可能为 true |
| `ll_*` | 主源原值，不被 KPL 覆盖 |
| `kpl_*_json` | KPL 多标签、多题材和多原值的排序去重 JSON 数组 |
| `normalized_row_hash` | 除哈希自身外全部规范化输出字段的 SHA-256 |

完整字段顺序、阈值和排除原因见 `schemas/limit_event_normalized_v1.json`；业务说明见
`docs/LIMIT_EVENT_NORMALIZED_V1.md`。

### 审计控制表

- `limit_event_ingest_runs`：每个接口、每次探针/回补/日更一行，记录 Git、脚本/清单哈希、
  日期范围、请求数、收取/写入行数、分区数量和脱敏错误摘要。
- `limit_event_partitions`：按运行追加分区校验与发布记录，保存请求参数哈希、原始/验收
  行数、是否触及接口上限、前后分区哈希和状态。业务唯一约束为
  `(run_id, source_endpoint, trade_date, partition_key)`。

控制表对 `(run_id, source_endpoint)` 建立唯一约束，所有分区和原始行均通过这一组合外键
引用运行，数据库层禁止跨接口错误挂接。`observed_forward` 还要求
`availability_quality='observed'`，而 `observed` 必须具有非空 `available_at`。

## 缺失值规则

- 未披露 PE、ROE、EPS 等必须保存为 `NULL`，不能填成零。
- API 返回空集不能自动解释成“当天确实为零”；核心表应保留旧数据并让任务失败。
- 报告历史财务数据时必须满足 `ann_date <= 报表日期`。
