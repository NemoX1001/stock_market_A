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
| `reports/复盘_<T>_专业版_明日策略_双线.xlsx` | 单文件双线版：总览 + M6 两 sheet + A线 两 sheet（每 sheet 顶部有策略线标注），由 `run_strategy_daily_flow.py` 合并产出 |
| `s26/daily_log.csv` | T 日信号侧记录 + 回填 fillable/filled/exited（人工字段仅填空保留） |

## 2. 每日操作

### 2.1 推荐：run_daily 一键闭环（2026-08-17 起含四源发布链）

`run_daily.py <T>` 是每晚唯一入口，顺序执行：① 四源发布链（§2.2 自动版，
dry-run → prepare → backup → publish，行数自动取、幂等、单源失败不阻断）→
② 数据入库 + 复盘 Excel → ③ `run_strategy_daily_flow.py`（M6 + A线 + BC1
三线明日策略，合并 Excel）→ ④ `fill_s2_6_trades.py` / `fill_m6_trades.py` /
`fill_s2_7_trades.py`（三线 T+1 收盘后回填，幂等）→ ⑤
`regime_forward_tracker.py`（前向 regime 分桶观察，只读本地，输出
`reports/regime_forward_tracker_latest.json`）。
四源在启动前只读预检，发布后再次核对；缺口不会阻断核心行情和报表，但会标为
“部分完成”。仅 kpl_list 缺席时保留方案 A 预览预案，其余缺口由策略工具按
原规则停止。相同数据库、相同交易日只允许一个 run_daily 实例运行。
退出码：0=完整成功，2=可选环节失败、降级或四源仍缺，1=入口/预检异常
或核心环节失败；定时任务应按退出码告警，不要只看“报表已生成”。
**`<T>` 可留空（2026-08-18 起）**：自动推断最近已收盘交易日（Tushare 交易日历，
四源链与三线策略使用同一日期），适合定时任务零参数调用；推断失败会明确提示并
要求显式传日期。

```bash
cd /home/xin_1001/workspace/stock_data
# T 收盘后一条命令（推荐 22:30 后跑，kpl_list 源端约 22:30 才出当天数据）：
#   四源发布链 + 数据入库 + 复盘 Excel + 三线策略 + trades 回填
venv/bin/python run_daily.py <T>
# 定时任务零参数版（自动推断最近已收盘交易日）：
venv/bin/python run_daily.py
# 四源已发布、只想重跑策略环节时：
venv/bin/python scripts/run_strategy_daily_flow.py --database stock_db --date <T>
# 跳过四源发布链（历史重放/已发布场景）：
venv/bin/python run_daily.py <T> --skip-four-sources
# 策略环节失败/想单独重跑某条线时：
venv/bin/python scripts/run_s2_6_daily.py --database stock_db --date <T>
```

注意：四源 dry-run 要求干净工作树（可复现性红线）——跑 `run_daily.py <T>` 前
先 `git commit` 当日已跟踪产物（m6/s26/s27 trades、daily_log 等），否则四源
环节会以明确信息失败；核心行情继续，但最终退出码为 2。

### 2.2 四源补齐（M6/A线 数据新鲜度前置；2026-08-17 起已并入 run_daily）

M6/A线 策略环节要求 `raw_limit_list_d` / `raw_kpl_list` /
`raw_kpl_concept_cons` / `raw_stk_auction` 四张源表都有 T 日数据，缺任一按设计
停止。**每晚 `run_daily.py <T>` 会自动执行本链**（幂等：当日已发布则跳过；
单源失败不阻断其余源与数据流水线）。以下手动链路保留用于历史回填/单独补源，
与 run_daily 内部执行完全同构（dry-run 取数 → prepare 只读计划 → backup 只读
备份 → publish `--apply` 发布，`<N>` 取 dry-run 汇总的目标行数）：

```bash
# ① limit_list_d
venv/bin/python scripts/backfill_limit_list_d_dry_run.py 20260817 20260817
venv/bin/python scripts/prepare_limit_list_d_publication.py   reports/limit_list_d_backfill_dry_run_20260817_20260817_<hash>   --target-database stock_db
venv/bin/python scripts/backup_limit_list_d_target.py   reports/limit_list_d_publication_plan_stock_db_<run_id>.json
venv/bin/python scripts/publish_limit_list_d.py <计划.json> <备份manifest.json> \
  --apply --confirm-target stock_db --confirm-rows <N1>
# ② kpl_list（工具名同构：backfill_kpl_list_dry_run / prepare_kpl_list_publication /
#    backup_kpl_list_target / publish_kpl_list）
# ③ kpl_concept_cons（backfill_kpl_concept_cons_dry_run / prepare_kpl_concept_cons_publication /
#    backup_kpl_concept_cons_target / publish_kpl_concept_cons）
# ④ stk_auction（backfill_stk_auction_dry_run / prepare_stk_auction_publication /
#    backup_stk_auction_target / publish_stk_auction）
```

各源完整设计与回滚见 `docs/LIMIT_LIST_D_*`、`docs/KPL_LIST_*`、
`docs/KPL_CONCEPT_CONS_*`、`docs/STK_AUCTION_*` 手册。

### 2.2.1 四源缺口应急（kpl_list 偶发缺日 → 预览预案，方案 A）

- 每晚 **22:30–23:00** 跑 `venv/bin/python run_daily.py <T>`（四源自动链；
  kpl_list 源端约 22:30 才出当天数据，是四源里最后一道闸）。
- 若当晚 `kpl_list` 仍缺（dry-run 五个标签全空 / `probe_kpl_list_gap.py` 确认
  源端无数据），**三线策略不再“缺则停”**，而是按**方案 A（2026-08-19 拍板）**
  自动降级为**预览预案**：
  - 信号工具（`m6_daily_signal.py` / `s2_6_daily_signal.py` /
    `s2_7_daily_signal.py`）检测到 kpl 缺席时，用替代口径（T 晚可得：
    `raw_limit_list_d` + `daily_price` + `raw_kpl_concept_cons` + 指数 +
    `stock_moneyflow`，v3 run-window NTM 规则 + 日线 is_limit 补齐 has_u，
    与 `crossval_kpl_substitute.py` 对拍同源）装配信号，CSV 增列 `preview=1`，
    daily_log notes 标注“kpl缺席预览：待9:25完整口径复核，预览≠下单依据”；
  - 编排器（`run_m6_daily.py` / `run_s2_6_daily.py` / `run_s2_7_daily.py`）
    在 Excel / 速览卡顶部红字标注预览警示，**不预登记 trades 行**
    （预览≠下单依据，9:25 复核后再正式预填）；其余源（`limit_list_d` /
    `kpl_concept_cons` / `stk_auction` 等）仍缺则停；
  - 验收器（`verify_*`）按库内 kpl 状态独立复算，并校验 CSV `preview`
    标记与库态一致（预览=缺席，正式=在场）。
- **次日 9:25 前**再跑一次 `venv/bin/python run_daily.py <T>`（幂等）：kpl_list
  补发后四源链自动发布 → 三线信号工具改走完整口径，**覆盖预览为正式信号**
  （`preview=0`）→ 编排器正式预填 trades → 以正式信号为准操作。
- 次日仍空 → 正式登记 `data_gap`（daily_log notes / CHANGELOG / PROJECT_STATUS
  留档），当日维持预览预案不实盘。
- 对拍结论（2026-08-19）：v3 run-window + dp 补齐后，Aug 短窗口 a1 信号一致
  **98.08%**、m6 vacuous；全窗口 a1 93.71%、m6 84.62%。预览用于“当晚准备”，
  差异由 9:25 正式口径兜底——这正是方案 A 接受预览的原因；若后续要求预览即
  实盘（改冻结策略本体，如 seal_med 口径），需先达到门禁 ≥95% 再讨论。
- 诊断工具：`venv/bin/python scripts/probe_kpl_list_gap.py <T>`（只读，直接探测
  Tushare 五标签/同族接口/交易日历 + 库内 raw_kpl_list 最新日期，输出“确认缺数据
  还是调用问题”的结论），缺口日复核时先跑它。
- 实例：**20260817 kpl_list 缺日**（5 次尝试全空：20:08/20:13/20:17/23:20/
  23:35），其余三源当日已发布；当日三线策略按当时口径缺则停（方案 A 落地前的
  历史行为），次日 9:25 后补发复核闭合。

### 2.3 手动分步（等同 run_strategy_daily_flow 内部步骤）

```bash
# ① M6 v2 冻结线：信号 + trades 预登记 + M6 Excel + 速览卡
venv/bin/python scripts/run_m6_daily.py --database stock_db --date <T>
# ② A线：信号 → 独立验收 → 明日策略 Excel + trades 预登记
venv/bin/python scripts/s2_6_daily_signal.py --database stock_db --date <T>
venv/bin/python scripts/verify_s2_6_daily_signal.py s26/signals/T_<T>.csv \
  --database stock_db --selection a1
venv/bin/python scripts/run_s2_6_daily.py --database stock_db --date <T>
# ③ 合并双线 Excel（总览 + M6 两 sheet + A线 两 sheet）
venv/bin/python scripts/merge_strategy_excels.py --date <T>
# ④ T+1 收盘后（数据补齐）：回填 A线 竞价/开盘/收益（可随时幂等重跑）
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
  `auction_price`/`open_price`/`exit_price`（T+1 开盘价，T+1 开盘卖封口基准）/
  `gross_return`/`net_return`（net 扣 20bp），并回填 `s26/daily_log.csv` 的
  `fillable`/`filled`/`exited`。
- **V1(2%) 条件退出并行记账**（研究线，2026-08-17 起）：T+1 收盘回填时自动判
  `cond_hold`——开盘价 ≥ up_limit(T)×1.02 → `1`（持有至 T+2 开盘卖，
  `cond_exit_date=T+2`，T+2 用日历感知解析，T+1 当天即可写出）；否则 `0`
  （≡ T+1 开盘卖，cond 收益=基准收益）。T+2 收盘后再重跑一次
  `fill_s2_6_trades.py`，回填触发笔的 `cond_exit_price`/`cond_gross_return`/
  `cond_net_return`。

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
  `exit_date/open_price/exit_price/gross_return/net_return/`
  `cond_hold/cond_exit_date/cond_exit_price/cond_gross_return/cond_net_return/`
  `notes`（cond_* = V1(2%) 条件退出并行记账，研究线，不参与判定）。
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
