# 首板评分 v1 walk-forward 报告设计

> 状态：设计草案（2026-08-09）。父协议：`docs/YOUZHI_FIRST_BOARD_RESEARCH_PROTOCOL.md`
> （§5 冻结与验证流程、§6 小本金验收门禁）；上级设计：
> `docs/FIRST_BOARD_SCORING_V1_DESIGN.md`（§6 前向模拟执行契约、§7 工具与落盘、
> §9 冻结与验收门禁、§10 版本迭代与反馈通道）。
> 本文定义 T4 第 4 步“已见样本 walk-forward 报告”的范围、滚动窗口、D+1 回放契约、
> 三层基准、输出清单与独立验收约定。只读、不调参、不写数据库、不接入 `run_daily.py`。

## 1. 目标与边界

目标：在候选构建器冻结件（提交 `449f626`，manifest SHA-256 `108c205c...dce1f`）之上，
对交集窗口 20250116–20260728 的已见样本输出一份可复现、可独立验收的 walk-forward
报告，回答三件事：

1. 母样本与候选漏斗走查：排除原因、特征缺失、竞价数据缺口，暴露口径风险；
2. 时间顺序滚动窗口稳定性：月度/市场状态分组下评分与收益区分度是否稳定；
3. D+1 前向模拟回放：按 §5 执行契约撮合每笔交易，输出账户净值与父协议 §6 门禁判定。

边界（与 v1 设计 §1/§6.2 一致）：

- 全部历史均为“已见样本”（父协议 §5.4）：报告必须显式标注，不得宣称任何历史日期是
  样本外；walk-forward 只做走查与稳定性分析，不是样本外验证；
- 权重、断点、min_score、每日 ≤2、止损 X=3%、熔断阈值全部冻结
  （`schemas/first_board_scoring_v1.json` + v1 设计 §6.1）：滚动窗口不产出、不拟合任何
  参数，只报告稳定性；任何“滚动重选参数”的行为都违反本文；
- 只读：输入为冻结 CSV + `daily_price`/`index_daily` 只读 SQL；输出只写 `reports/`；
- 报告通过门禁 ≠ 进入真实资金：仅构成“冻结前向模拟配置”的前置条件（v1 设计 §9 第 4 条），
  真实资金仍需父协议 §5 的前向模拟与人工记录；
- 不修改候选构建器、不重算评分、不覆盖旧候选与模拟成交记录。

## 2. 输入与窗口

| 输入 | 来源 | 用途 |
|---|---|---|
| `candidates.csv.gz` | `reports/first_board_scoring_dry_run_20250116_20260728_449f6263e354_20260809_185219/` | 全候选（含 excluded）、排除原因、分项分、排名、top2、`d1_*` 诊断列 |
| `market_summary.csv.gz` | 同上 | 每日市场情绪与候选数走查 |
| `daily_price`（只读 SQL） | 生产库 | D+1/D+2 `open/high/low/close/pre_close/up_limit/down_limit/adj_factor`，回放撮合与一字板判定 |
| `index_daily`（只读 SQL） | 生产库 | 机会成本基准（上证/深成/创业板等，见 §6） |
| `strategy_picks_versioned`（只读 SQL，旧口径锚点） | 生产库 | 第一层基准双轨之一（复算逆势首板，见 §6） |
| 竞价研究层冻结 CSV（诊断） | `reports/stk_auction_research_dry_run_.../` | `d1_auction_*` 缺失区间披露（当前仅诊断，w5=0） |

窗口：

- 交集窗口 D ∈ [20250116, 20260728]：369 个交易日、366 个首板日；
- 回放撮合只对 `excluded=false` 且 `is_top2=true` 且 `total_score >= 0.5` 的候选进行；
  D+1/D+2 缺行情或公司行动不可靠的候选计入“无行情不可撮合/不可评估”诊断，不伪造成交；
- 候选构建器输出的 `d1_open_pct/d1_amplitude/d1_pct_chg/d1_auction_*` 仅作走查与
  诊断，回放以 `daily_price` 原始 OHLC 为准（与 `backtest_strategy_execution.py`
  同源口径）。

### 2.1 数据质量披露（报告必含）

- `stk_auction` 竞价层在 20250909–20260203 连续 97 个交易日 SZ/BJ=0、SH 每天约 8,000
  代码（正常约 3,400），疑似回补期口径异常：该区间 `d1_auction_*` 标 `missing`，w5=0
  不污染评分；报告必须单独披露该区间，禁止用竞价列做任何盘中判定（D6 冻结）；
- 候选行 `d1_*` 总缺失率约 14.7%：缺行情候选一律“不可撮合”，不补价、不伪造成交；
- `limit_details` 在交集窗口 0 行：一字板判定只用事件层 `ll_first_time`（与候选
  构建器一致），报告中注明该缺口不影响 v1 判定来源。

## 3. 母样本与候选漏斗走查

输出 `pool_survey.csv.gz`（全事件行，grain=`trade_date+ts_code`）与
`survey_summary.csv.gz`（按日/按月/按排除原因聚合）：

1. 全事件分布：`event_type`、主板/非主板、ST、上市时长分位、成交额分位；
2. 排除漏斗：19,619 事件首板 → 各 `exclude_reasons` 计数（`event_conflict`、
   `source_gap`、`not_main_board`、`st_excluded`、`listed_below_60_days`、
   `amount_below_5_yi`、`one_word_board_open_instant`、`first_limit_time_unreliable`、
   `event_type_not_U`、`not_first_board`、`not_research_eligible_post_close`）→
   6,139 合格 → 每日候选数分布（0/1/2 只日数）→ 614 条 top2；
3. 特征缺失矩阵：17 个分项输入特征逐项 `missing_reason` 计数；`d1_auction_*` 与
   `d1_*` 行情列按 §2.1 披露；
4. 旧口径对账：候选行含 `legacy_vol_ratio>1.2`、`legacy_top8` 对照标记时，输出与
   旧逆势首板信号的交集/差集计数（`FIRST_BOARD_LEGACY_REVIEW.md` §3 双轨）。

## 4. 时间顺序滚动窗口（稳定性走查）

参数（v1 初始冻结建议值，写入清单，禁止在已见样本上重选；拍板项 WF1）：

- 滚动窗口 W = 60 个交易日；步长 H = 20 个交易日；起点 S0 = 20250116；
- 每个窗口输出：交易日数、eligible/top2 数、分项分均值、`total_score` 分位、
  区分度指标（窗口内 top2 相对合格母样本的 D+1 净收益均值差、分项分数与 D+1 收益
  的相关方向）。

规则：

- v1 权重冻结，滚动窗口内不做任何参数拟合；“滚动训练+滚动验证”仅用于月度/季度
  稳定性与区分度方向检查；
- 若某窗口出现分项特征区分度失效或方向翻转 → 按 v1 设计 §10.2(5) 作为 v1.1 特征
  审查证据登记，不改 v1 参数；
- 市场状态分组：按 `sh_index_pct` 近 20 日累计涨跌幅分 涨 / 跌 / 震荡，
  输出 `group_performance.csv.gz`（月、市场状态、市值三分位 × 收益统计），
  供父协议 §6 第 5 条“无单一组贡献”门禁判定的输入。

## 5. D+1 前向模拟回放契约（执行引擎）

### 5.1 账户与资金

- 虚拟初始资金 100 万，双资金槽（sleeves=2），主账户只做每日 Top1，等权；
- Top2 只进敏感度报告（变体 `top2_all`，仅统计、不进门禁；拍板项 WF5）；
- 完整成本 20bp（一次性从净收益扣除，与 `backtest_strategy_execution.py`
  `DEFAULT_COST_BPS=20` 一致）；
- 价格全部按 `adj_factor` 复权；D+1/D+2 复权因子缺失或价格连续性破坏
  （`|pre_close/d1_close - 1| > 0.005`）→ `unresolved_corporate_action`，
  不计入可成交笔数。

### 5.2 买入（D+1）

- 可买：D+1 开盘价买入回放；历史无 9:25 竞价价数据，**回放假设 = D+1 open 近似
  竞价/连续竞价首笔可成交价**（明示假设，拍板项 WF3；前向模拟阶段改用人工记录的
  9:25 竞价价，两者在报告中分列）；
- 不可买：D+1 一字涨停（`d1_open >= d1_up_limit - 0.01 且 d1_low >= d1_up_limit - 0.01`）
  → `one_word_limit_up_unbuyable=true`，不建仓、不计入可成交笔数、不伪造收益
  （父协议“结果不能依赖不可买的一字板”）；
- 缺 D+1 行情 → `no_d1_price`，不建仓。

### 5.3 卖出与止损

- 默认：未触发止损时 D+2 收盘卖出（`d2_close` 复权）；
- 止损（D+1 盘中，v1 设计 §6.1 D11）：
  - 锚 = D+1 9:25 竞价价；**回放近似 = D+1 open**（WF3，与前向模拟分列）；
  - 触发 = D+1 盘中价 ≤ 锚 × (1 - 3%)；无分钟数据 → 以 `d1_low <= 触发价` 近似判定；
  - 成交价 = `min(触发价 × (1 - 滑点), d1_low)` 保守取法；滑点 v1 初始建议 0.5%
    （拍板项 WF2，冻结后禁止重选）；
  - 止损后当日即卖出（D+1），记录 `exit_reason=stop_loss`；
- 不可卖（持仓顺延）：D+1 一字跌停（`d1_open <= d1_down_limit + 0.01 且
  d1_low <= d1_down_limit + 0.01`）→ `one_word_limit_down_unsellable=true`，
  不顺延则不计收益、不计入可成交笔数；顺延至 D+2 收盘卖出，若仍一字跌停继续顺延
  （记录 `held_over` 与未平仓标记，极端情形计入诊断，不计入可成交笔数）；
- D+1 未止损且 D+2 一字跌停 → 同样顺延。

### 5.4 熔断与空仓（D12）

- 熔断计数：按“可成交的止损卖出笔数”连续计数；一字跌停不可卖不计数；
- 连续 3 笔止损 → 自下一交易日强制空仓 5 个交易日（`circuit_breaker_reason=
  consecutive_stop_loss_3`）；
- 近 20 个交易日账户净值回撤 ≤ -12% → 自下一交易日强制空仓至当月结束且至少 5 个
  交易日（取满足两者的较晚日期；`monthly_drawdown_12pct`）；
- 熔断期间候选构建器照常输出研究候选，账户不建仓并记录原因；
- 空仓：当日 0 只合格候选或 `total_score < 0.5` → 空仓（`no_candidate` /
  `score_below_threshold`），净值持平，**禁止降阈值补位**（v1 设计 §6.1）。

### 5.5 事件时序与防穿越

- 候选只用 D 及以前数据（候选构建器已保证）；回放只用 D+1/D+2 行情，不向前引用；
- `d1_auction_*` 当前仅诊断（D6=A，w5=0），回放引擎不消费竞价列做任何决策；
- 一字板判定只影响“可成交/可评估”口径，不反向修改候选或评分。

## 6. 三层基准

1. 首板母样本等权（双轨，`FIRST_BOARD_LEGACY_REVIEW.md` §3）：
   - 旧口径锚点：`strategy_picks_versioned`（`69b45c26...`）复算逆势首板信号，
     D+1 open 买入 / D+2 close 卖出、成本 20bp，目标复现最差 10% 分位 -9.593%；
   - v1 新口径母样本：全部合格候选（`excluded=false`）等权 D+1 open / D+2 close、
     成本 20bp，作为 Top1 策略的 edge 对照；两口径差异在报告中明示，不混算；
2. 机会成本：`index_daily` 已有指数（上证 `000001.SH`、深成 `399001.SZ`、
   创业板指 `399006.SZ`、科创50 `000688.SH`、北证50 `899050.BJ`）同期日收益；
   **沪深300/万得全A 当前不在采集集**（拍板项 WF4：默认先以上证+深成+创业板指
   对照，数据层回补 `000300.SH`/全A 历史后作为新增对照列，不改执行口径）；
3. Calmar 型：几何收益 ÷ |最大回撤|（双资金槽净值），版本间与门禁间可比。

## 7. 输出清单与门禁判定

输出目录：`reports/walk_forward_v1_report_20250116_20260728_<提交>_<时间戳>/`
（0700 目录 / 0600 文件，全部 CSV 带逐行 `row_hash`）：

| 文件 | 内容 | grain |
|---|---|---|
| `pool_survey.csv.gz` | 全事件走查 + 排除原因 + 缺失标记 + 旧口径对照 | `trade_date+ts_code` |
| `survey_summary.csv.gz` | 按日/按月/按排除原因聚合 | 日期/组 |
| `rolling_windows.csv.gz` | 滚动窗口稳定性统计 | `window_id` |
| `group_performance.csv.gz` | 月/市场状态/市值分组收益 | 组 |
| `trades.csv.gz` | 每笔撮合：D、代码、D+1/D+2 日期、锚价、触发价、成交价、卖出价、净收益、一字板/顺延/熔断/不可评估标记、sleeve | 每笔 |
| `equity.csv.gz` | 账户日净值：sleeve0/1、account_equity、日收益、drawdown、空仓/熔断原因 | 交易日 |
| `gates.csv.gz` | 父协议 §6 六项门禁逐项：阈值、实测值、passed、证据 | 每项 |
| `audit.json` / `manifest.json` | 输入/输出哈希勾稽、git 绑定、参数冻结件哈希 | — |

门禁（父协议 §6，`gates.csv.gz` 逐项判定）：

1. 成本后平均收益与中位收益均 > 0；
2. Top1 双资金槽最大回撤 ≤ 15%；
3. 最差 10% 分位收益 > -6%，且相对首板母样本 -9.593% 有明确收敛；
4. 结果不依赖不可买的一字板（`one_word_limit_up_unbuyable` 不计入成交/收益）；
5. 单月、市场状态和市值分组不得出现收益完全由单一组贡献；
6. 前向模拟“理论成交价 vs 人工记录成交价”偏差单独报告（真实前向模拟阶段；
   历史回放只输出理论口径与假设披露）。

## 8. 工具与独立验收

新增工具（只读、无 `--apply`，按 v1 设计 §7 与既有先例）：

- `scripts/run_walk_forward_dry_run.py`：
  - 要求干净工作树，绑定候选构建器冻结提交 `449f626` 与脚本/契约/输入 manifest
    的 SHA-256（以哈希绑定，非 HEAD 相等）；
  - 输入：`--candidates-dir`（默认上述冻结产物）+ `daily_price`/`index_daily`/
    `strategy_picks_versioned` 只读 SQL（`default_transaction_read_only=on`）；
  - 输出 §7 全部文件；参数（W/H/滑点/止损 X/熔断阈值）从冻结清单读取，无调参入口；
- `scripts/verify_walk_forward_dry_run.py`（独立验收器）：
  - 逐行复算 `row_hash`（复刻内存值格式化规则：数值 `%.10g`、bool→`1/0`、缺失→空）；
  - 复算撮合规则：一字涨停不可买、一字跌停不可卖顺延、止损触发价与成交价保守取法、
    熔断连续 3 笔与回撤熔断、空仓判定、sleeve 轮换；
  - 复算三层基准与门禁逐项，业务键唯一，DB 写入 0，audit/manifest 勾稽；
- `tests/test_walk_forward_dry_run.py`：离线撮合边界用例（一字涨停/一字跌停/止损边界
  等于/低于触发、滑点取法、熔断边界第 3 笔、回撤熔断日历、空仓不补位、公司行动排除）。

## 9. 待拍板项与冻结流程

待拍板（拍板后写入清单与本文，任何调整必须开新版本）：

| 编号 | 决策点 | v1 建议 | 影响 |
|---|---|---|---|
| WF1 | 滚动窗口 W/H | W=60 交易日、H=20 | 稳定性走查粒度；冻结后禁止重选 |
| WF2 | 止损成交滑点 | 0.5% | 止损成交价口径；冻结后禁止重选 |
| WF3 | 回放买入/锚点近似 | D+1 open 近似竞价价 | 明示假设；前向模拟用人工 9:25 竞价价 |
| WF4 | 基准第二层指数可用性 | 先上证+深成+创业板指；沪深300/全A 回补后新增列 | 只增对照列，不改执行口径 |
| WF5 | Top2 敏感度变体 | 进报告、不进门禁 | 报告范围 |

冻结流程（对齐 v1 设计 §9）：

1. 本文 + 清单（含 WF1–WF5 拍板结果）干净提交 + SHA-256 + `git_dirty=false`；
2. `run_walk_forward_dry_run.py` 离线测试通过 → 短区间（20250116–20250131）验证 →
   全区间 dry-run；
3. 独立验收器固化并正式验收通过（先例：`verify_first_board_scoring_dry_run.py`）；
4. 报告输出后登记 CHANGELOG/PROJECT_STATUS/DEVELOPMENT_STANDARD/TECHNICAL_INDEX，
   冻结前向模拟配置；门禁判定为“预判”，真实门禁以前向模拟为准（父协议 §5/§6）。

## 10. 后续步骤

1. 本文与 WF1–WF5 拍板 → 冻结提交；
2. 实现 `run_walk_forward_dry_run.py` + 离线测试 → 短区间 → 全区间；
3. 独立验收器 + 正式验收 → 输出报告 → 判定门禁预判；
4. 冻结前向模拟配置 → 开始真实前向模拟（每日人工记录 9:25 竞价与成交，
   至少 40 个交易日且 30 笔可成交，父协议 §5/§6）。
