# S2-6 每日编排运行手册（run_s2_6_daily，A线速翻倍研究线）（2026-08-16）

> 上级契约：`docs/S2_6_FORWARD_DESIGN.md`（A 线每日信号 + 前向模拟框架）与
> `docs/S2_5_GATED_PRECHECK.md`（A1 判定线语义）。本工具把 S2-6 A 线每日流程
> 收敛为**一键编排**：T 收盘后 `run_daily.py` 手工补完当日数据，先跑
> `s2_6_daily_signal.py` 生成信号 CSV，再跑本工具即产出“A 线明日策略 +
> 9:25 预案”，并**明确标注与 M6 v2 冻结线的策略差异**。

## 1. 职责与输入输出

只读库（数据库写入 0 行）；不接入 `run_daily.py` 正式产物链；不改动 M6 冻结
工具与产物（与 M6 并行）。输入：T 日数据已在库（四源 + 行情/指数）+ 当日 A 线
信号 CSV。输出：

| 产物 | 说明 |
|---|---|
| `reports/复盘_<T>_专业版_明日策略_A线.xlsx` | 原复盘追加 `🎯明日策略·A线速翻倍` / `⏰9：25预案·A线速翻倍` 两 sheet 另存；**不覆盖**原复盘，也与 M6 的 `_明日策略.xlsx` 分开 |
| `s26/plans/next_day_<T+1>.md` | A 线速览卡（T+1=下一交易日；来源：库 / Tushare 交易日历 / 周历估算回退） |
| `s26/trades.csv` | A 线信号日预登记/回填（T 收盘编排时生成 T 行，`exit_date=T+1`；T+1 收盘后重跑自动回填竞价/开盘/收益） |
| `s26/daily_log.csv` | T 日信号侧记录 + 回填 fillable/filled/exited（人工字段仅填空保留） |

## 2. 每日操作

```bash
cd /home/xin_1001/workspace/stock_data
# ① T 收盘后：run_daily 手工补完数据（并生成复盘 Excel export_report）
# ② 生成当日 A 线信号（默认最新交易日，a1 判定线）
venv/bin/python scripts/s2_6_daily_signal.py --database stock_db
# ③ 独立验收（推荐每次跑完都做）
venv/bin/python scripts/verify_s2_6_daily_signal.py s26/signals/T_<T>.csv \
  --database stock_db --selection a1
# ④ 一键编排：A 线明日策略 + 9:25 预案写入 Excel（另存 _明日策略_A线.xlsx）
#    同时生成 s26/trades.csv 预登记行（T 信号 exit_date=T+1）
venv/bin/python scripts/run_s2_6_daily.py --database stock_db
# ⑤ T+1 收盘后（数据补齐）：回填竞价/开盘/收益（可随时幂等重跑）
venv/bin/python scripts/fill_s2_6_trades.py --database stock_db
```

- `--date YYYYMMDD`：指定信号日（默认最新交易日；历史日重跑/补跑可用）。
- 若 ④ 报“未找到 A 线信号 CSV”，先执行 ②。
- 若 ④ 报“数据未就绪”，先补齐四源（`limit_list_d`/`kpl_list`/
  `kpl_concept_cons`/`stk_auction`）与 `daily_price`/`index_daily` 后再跑。

## 3. 数据新鲜度自检（缺则停）

复用 M6 编排口径：启动即检查 `daily_price` / `index_daily` / `raw_limit_list_d`
/ `raw_kpl_list` / `raw_kpl_concept_cons` / `raw_stk_auction` 均有 `trade_date=T`
数据，`stock_basic` 非空；任一缺失直接报错退出（提示先跑 `run_daily`）。

## 4. T+1 9:25 人工步骤（Excel 预案 sheet / 速览卡已列分支）

- 09:15–09:25：打开 `复盘_<T>_专业版_明日策略_A线.xlsx` 的
  `⏰9：25预案·A线速翻倍` sheet 或 `s26/plans/next_day_<T+1>.md`。
- 逐笔按执行分支：竞价价 ≤ 挂单价且非一字板 → 按挂单价买入；
  竞价价 > 挂单价 → 不追价；T 日一字板 → 不挂单。
- 9:25 人工确认动作：在 `s26/trades.csv` 对应行填写 `filled`/`fill_reason`/
  `notes`（仅填空保留，已有值不覆盖）；`auction_price` 由库 `raw_stk_auction`
  在 T+1 数据到位后自动回填（就是当日真实竞价价）。
- T+1 收盘后重跑 `fill_s2_6_trades.py`（或重跑 `run_s2_6_daily.py`）：自动回填
  `auction_price`/`open_price`/`exit_price`（T+1 开盘价，T+1 开盘卖封口）/
  `gross_return`/`net_return`（net 扣 20bp），并回填 `s26/daily_log.csv` 的
  `fillable`/`filled`/`exited`。

## 5. Excel 融合说明

- 追加方式：openpyxl 加载原 `复盘_<T>_专业版.xlsx`，新增两 sheet
  （`🎯明日策略·A线速翻倍`、`⏰9：25预案·A线速翻倍`），插到「总览」之后，
  另存为 `复盘_<T>_专业版_明日策略_A线.xlsx`；原文件与 M6 产物均不变。
- 幂等：重复运行先删同名 sheet 再重建，不会叠加。
- `🎯明日策略·A线速翻倍`：T/T+1、信号来源、【策略差异对照】（M6 v2 冻结线
  vs S2-6 A线研究线的定位 / 空仓规则 / 判定线 / 买卖点 / 状态差异）、
  【今日概况】（a1 可成交信号数 + a2/a3/a4/b1 并行记账 + 情绪档/大盘/最高板/
  封单中位）、【信号清单】。
- `⏰9：25预案·A线速翻倍`：总纲（与 M6 同一撮合口径；A线无空仓规则）+ 单笔
  执行分支 + 信号速查表。

## 5.5 trades 预登记与回填（fill_s2_6_trades）

- 列：`trade_date/ts_code/name/layer/board_streak/theme_leader/up_limit/`
  `one_word_t_open/selection/line/auction_price/filled/fill_reason/`
  `exit_date/open_price/exit_price/gross_return/net_return/notes`。
- `filled` 默认 = 竞价价 ≤ up_limit(T) 且 T 非一字板；T 日一字板置 0；竞价/行情
  缺失留空待人工。人工列（filled/fill_reason/notes）仅填空，重复运行不覆盖。
- 幂等：`merge_existing` 只增不删，历史行原样保留；派生列每次重算。

## 6. 与 M6 的关系（并行，不互相覆盖）

| 维度 | M6 v2（冻结慢线） | S2-6 A线（速翻倍研究线） |
|---|---|---|
| 产物 | `复盘_..._明日策略.xlsx` + `m6/plans/` | `复盘_..._明日策略_A线.xlsx` + `s26/plans/` |
| 空仓 | up/过热空仓 | 全环境交易（无空仓规则） |
| 判定线 | L1 题材领涨 × 首封早 | a1 = 封单强 × 扩散≥3 × 首封早 |
| 状态 | 冻结固化 | 前向模拟（≥40 交易日 / ≥30 笔可成交） |

## 7. 边界与诚实声明

- 产物是**决策清单/预案**，不是交易指令；真实成交以次日 9:25 竞价为准
  （`docs/S2_6_FORWARD_DESIGN.md` §4）。
- A 线判定线 a1 全环境交易，无 M6 v2 空仓规则——这是**设计点**（S2-3dim/S2-5
  显示 up/热环境最强），环境方向通过 a2/a3/a4/b1 并行记账对撞观测，样本外
  结论以前向 ≥40 交易日 / ≥30 笔为准。
