# `limit_event_normalized` v1 规范化研究契约

状态：实现与全区间只读 dry-run 均已完成（冻结提交 `1c582f6`，2026-08-02 执行，2,078 个
交易日、248,422 个规范化股票日，只读事务、数据库 0 写入）；独立落盘验收
（`scripts/verify_limit_event_normalized_dry_run.py`）待执行。

## 1. 边界

本层把已发布的 `raw_limit_list_d` 和 `raw_kpl_list` 合并为本地研究资产，但本阶段：

- 不创建数据库表、视图或临时表；
- 不修改 `run_daily.py`、`strategy_picks` 或任何既有策略结果；
- 不调用 Tushare；
- 只在 PostgreSQL `READ ONLY` 事务中查询，结束时显式回滚；
- 只向 Git 忽略的 `reports/` 写压缩 CSV、摘要和哈希清单。

机器可读契约是 `schemas/limit_event_normalized_v1.json`，本文解释其业务含义。

## 2. 粒度与事件口径

唯一业务键为 `(trade_date, ts_code)`。KPL 同一股票日的多标签先聚合，不允许标签行数直接
膨胀事件数。

| 规范事件 | `limit_list_d.limit` | KPL 标签 |
|---|---|---|
| `U` | `U` | `涨停`、`自然涨停`，两者兼容且共同映射为 `U` |
| `D` | `D` | `跌停` |
| `Z` | `Z` | `炸板` |
| `UNRESOLVED` | 无 | KPL 同日存在两个以上互斥事件类型 |

`竞价` 是附加标签，不单独生成涨停事件。只有竞价、没有涨停/跌停/炸板标签的 KPL 股票日
不进入本事实层，未来由 `auction_open_daily` 处理。

## 3. 主事实源与回退

`limit_list_d` 从 20191128 起是唯一事件主事实源：

1. 主源存在时，`event_type` 固定采用原始 `U/D/Z`；KPL 不得覆盖。
2. 主源与 KPL 事件不一致时保留主源结果，同时设置 `event_type_disagreement=true`。
3. 20191128 起只有 KPL 事件、主源缺失时，记录仍进入审计输出，但
   `primary_source=kpl_list_unconfirmed`、`research_eligible_post_close=false`。
4. 20191128 前主源尚无历史覆盖，KPL 只有一个事件类型时允许
   `primary_source=kpl_list_fallback`。
5. KPL 自身存在互斥事件标签且没有主源时，事件为 `UNRESOLVED`，禁止进入核心研究。

因此“来源缺失”与“来源冲突”分开表示：`source_gap` 不自动等同于 `event_conflict`。

## 4. 冲突与质量规则

| 字段 | 触发条件 | 后果 |
|---|---|---|
| `kpl_internal_event_conflict` | KPL 同一股票日映射出两个以上 U/D/Z | 保留全部标签；无主源时排除 |
| `event_type_disagreement` | 主源 U/D/Z 不在 KPL 映射类型中 | 主源不变，进入冲突报告 |
| `pct_chg_material_difference` | 两源涨跌幅绝对差大于 0.01 个百分点 | 两侧原值均保留，不覆盖 |
| `amount_material_difference` | 差额同时大于 100 元和主源成交额的 0.1% | 两侧原值均保留，不覆盖 |
| `name_variant` | 去除空白后名称仍不同 | 仅提示命名变体，不作为事件冲突 |
| `ll_zero_market_placeholder` | `close=0`、`pct_chg=-100` 且辅助行情为 0/空 | 原始值保留，规范研究排除 |
| `ll_zero_time_sentinel` | 首次或最后时间为 `"0"` | 当作缺失，不解释为午夜 |
| `ll_first_time_after_last_time` | 两个有效时间解析后首次晚于最后 | 原值保留并显式标记 |

`turnover_ratio` 与 KPL `turnover_rate` 在真实样本中存在明显口径差异，v1 禁止跨源比较或
互相回填。KPL 的竞价数值也不进入 v1 事件特征，只保留 `kpl_has_auction`。

## 5. 未来信息隔离

当前两源历史发布记录均为 `availability_quality=unknown` 且 `available_at=NULL`。因此 v1
对所有历史行强制：

| 字段 | 值 |
|---|---|
| `decision_time_scope` | `post_close_only` |
| `eligible_pre_open` | `false` |
| `eligible_intraday` | `false` |
| `pit_safe_historical_claim` | 只有主事实源为 `observed_forward` 才可能为 true |

`eligible_post_close=true` 仅表示该事件通过结构和质量门禁，可以做标注为“历史可得时间
未知”的收盘后研究；它不证明当日收盘时真的能取得后来查询到的题材、原因或封板路径。
首次/最后封板时间可以作为事后路径标签，但在前向观测证据建立前不得用于历史盘中打板信号。

## 6. 字段组

完整字段顺序见机器契约。主要分组如下：

| 分组 | 关键字段 |
|---|---|
| 业务键 | `trade_date`、`ts_code` |
| 主事实 | `event_type`、`primary_source`、`primary_name`、`industry` |
| 来源状态 | `source_presence`、`source_gap`、两源存在标记、KPL 标签/事件 JSON |
| 冲突 | `event_conflict`、`attribute_conflict`、各子冲突与原因 JSON |
| 研究门禁 | `research_eligible_post_close`、排除原因、三种决策时点资格 |
| 可得性 | 主源/补充源 availability/history quality、`pit_safe_historical_claim` |
| 溯源 | 两源运行 UUID、源行 SHA-256、真实取得时间 |
| 主源原值 | `ll_*` 行情、市值、资金、封板时间、开板次数和连板字段 |
| KPL 补充 | 名称、题材、原因、状态、路径时间和数值原值 JSON 数组 |
| 规范化审计 | 三项主源质量标记、`normalized_row_hash` |

JSON 数组按值排序、去重后序列化；规范化行哈希覆盖除哈希字段自身以外的全部输出列。
机器契约显式声明布尔字段，保证内存中的 `bool` 与 CSV 中的 `True/False` 文本得到同一哈希。

## 7. 真实数据审计基线

设计前只读审计得到：

- `raw_limit_list_d`：161,958 行、1,615 日、161,958 个股票日；
- `raw_kpl_list`：578,056 行、2,078 日、399,061 个股票日；
- KPL 有 153,428 个股票日包含多标签，最多 4 个标签；
- 415 个 KPL 股票日出现互斥事件标签；
- 在 20191128–20260728 重叠区间，两源事件同时存在 156,753 个股票日，主源单边
  5,205 个，KPL 事件单边 43,960 个；
- 主源质量冻结为时间倒序 6、零时间 9、零行情占位 9；
- 双源成交额绝大部分只存在个位数元的取整差；超过 v1 阈值的真实样本为 2 个，其中
  `688336.SH` 20250527 同时存在涨幅和成交额重大差异。

这些数字是审计基线，不应硬编码成运行通过条件；全区间 dry-run 会重新计算并写入清单。

## 8. Dry-run 输出

命令：

```bash
python scripts/build_limit_event_normalized_dry_run.py 20180102 20260728 \
  --database stock_db
```

工具没有 `--apply`。输出目录权限为 0700，文件为 0600：

| 文件 | 内容 |
|---|---|
| `normalized.csv.gz` | 全部规范化股票日和逐行哈希 |
| `conflicts.csv.gz` | 来源缺失、事件/属性冲突或研究排除行 |
| `daily_summary.csv` | 每日 U/D/Z、资格、缺口和冲突计数 |
| `summary.json` | 全区间汇总与未来信息门禁 |
| `manifest.json` | Git、脚本/SQL/契约/文件哈希、权限边界和零写入证明 |

生成器要求 Git 工作树干净，拒绝覆盖既有目录。数据库连接必须进入只读事务并显式回滚。

落盘后必须在同一冻结提交、干净工作树中执行独立验收：

```bash
python scripts/verify_limit_event_normalized_dry_run.py reports/<运行目录>
```

验收器不连接数据库，逐行从压缩 CSV 文本重建字段类型并复算哈希，同时验证严格业务键、
冲突报告精确子集、每日/全量汇总、所有文件 SHA-256、0700/0600 权限、代码与契约绑定、
未来信息门禁以及数据库/策略零写入声明。

## 9. 20260728 真实只读 Smoke

不落盘 smoke 取得 140 个唯一股票日：U/D/Z 为 68/50/22；两源同时存在 128、KPL 单边
10、主源单边 2。严格门禁后 130 个主源事件可用于收盘后研究，10 个 KPL 单边事件只保留
审计；盘前和盘中资格均为 0，数据库写入 0。

本 smoke 证明查询和字段类型兼容，但不能代替冻结提交后的全区间本地 dry-run。

## 10. 全区间 dry-run 冲突审计与归类（2026-08-06）

数据来源：`reports/limit_event_normalized_v1_20180102_20260728_1c582f6491be_20260802_212212/`
（冻结提交 `1c582f6`）。以下数字为只读复算，不连接数据库、无任何写入。

### 10.1 冲突报告构成（conflicts.csv.gz，91,863 行）

| 类别 | 行数 | 说明 |
|---|---:|---|
| `source_gap`（仅一源存在） | 91,669 | KPL 单边 86,464、limit_list_d 单边 5,205 |
| `event_conflict`（事件冲突） | 425 | 构成见 10.2 |
| `attribute_conflict`（属性冲突） | 2 | 明细见 10.3 |
| `name_variant`（名称变体） | 0 | 未触发阈值 |

### 10.2 事件冲突 425 行构成

| 子类 | 行数 | 说明 |
|---|---:|---|
| `kpl_internal_event_conflict` | 415 | KPL 单日多标签互斥，如 `["炸板","跌停"]`、`["炸板","竞价","跌停"]`、`["涨停","炸板"]` |
| `event_type_disagreement` | 10 | 主源与 KPL 事件类型不同（主源 Z 记 D/U 等） |
| `amount_material_difference` | 2 | 双源成交额超过阈值 |
| `pct_chg_material_difference` | 1 | 其中 1 行同时含金额与涨幅重大差异 |

415 行 KPL 内部冲突中 233 行无法确定单一事件类型，落入 `UNRESOLVED`；其余 182 行按
主事实规则归入 Z（147）或 U（35）。UNRESOLVED 分布跨 2018–2026 各年，全部为 KPL 单边
行，无 limit_list_d 对照。

### 10.3 属性冲突 2 行

| 日期 | 代码 | 事件 | 主源数值 | KPL 数值 |
|---|---|---|---|---|
| 20200831 | 600356.SH | U | amount 93,578,882 | 93,453,482 |
| 20250527 | 688336.SH | Z | pct 14.42 / amount 942,564,624 | pct 15.31 / amount 1,203,880,876 |

两行均保留双源原值与冲突标记；688336.SH 为既知重大差异样本。

### 10.4 20260728 双源差异 7 只的归类结论

此前未归类的 7 只"KPL 涨停但 limit_list_d 未收录"股票已全部定位，且全部为 ST/*ST：
000909.SZ \*ST数源、002082.SZ ST万邦、002211.SZ ST宏达、300290.SZ ST荣科、
301139.SZ \*ST元道、603429.SH \*ST集友、688496.SH \*ST清越。

根因：`limit_list_d`（Tushare）涨停池系统性不收录 ST/*ST，而 KPL 收录。

| 证据 | 数值 |
|---|---:|
| 20260728 limit_list_d 涨停 U | 61 只，其中 ST 0 只 |
| 20260728 KPL 涨停 U | 68 只，其中 ST 7 只 |
| 重叠窗口（20191128–20260728）KPL 单边 U | 20,849 行，ST 占 98.5%（20,543） |
| 重叠窗口 limit_list_d 收录 U | 99,648 行，ST 仅 0.04%（37） |

设计决策：v1 对这些行保留双源原值与 `missing_authoritative_limit_list_d` 排除标记，
不授予收盘后研究资格；ST 单边事件是否纳入研究由后续显式决策（例如 ST 题材研究），
决策前维持排除，避免把单一来源口径当成权威事件。

### 10.5 与独立验收的关系

本审计在冻结提交 `1c582f6` 的落盘资产上只读复算，是对 `summary.json` 汇总的交叉核对；
`scripts/verify_limit_event_normalized_dry_run.py` 的逐行哈希独立验收仍需在干净工作树
的冻结提交上执行并记录结果。
