# S2-6 前向模拟立项 设计（A 线每日信号，与 M6 并行）（2026-08-16）

> 上级契约：`docs/S2_5_GATED_PRECHECK.md`（§6 判定：5 条结构线过 e1–e6——
> A1 n=1126 +2.26%/PF 7.88/回撤 −12.4%；环境维度=增强项非必要条件；封单×扩散
> 是回撤控制关键）、`docs/S2_3DIM_FACTOR_DIAG.md`（结构诊断）、
> `docs/M6_FORWARD_SIM_DESIGN.md`（前向模拟框架：≥40 交易日、≥30 笔可成交、
> 人工 9:25 竞价记录）、`docs/S2_EXIT_PRECHECK.md`（退出封口：T+1 开盘卖）、
> `docs/S2_BUYPOINT_PRECHECK.md`（买点封口：T 日涨停排队买）。
> 用户拍板（2026-08-16）：既有 M6/S2 冻结；"速翻倍"研究线并行，S2-6 前向立项
> 以 A1 为判定线、A2/A3/A4/B1 并行记账。
> 状态：首次跑批完成（20260814，a1 判定线，信号 1 笔，独立验收全过）；
> 工具+验收+模板+离线测试就绪（17 项通过）。提交待用户执行。

## 1. 定位与动机

- S2-5 已在标准门禁下确认 A 线结构成立（5 条过线）。S2-6 把 A 线落成每日信号
  工具（T 收盘决策 → 次日信号清单），进入与 M6 并行的前向模拟：真实日历 ≥40
  交易日、≥30 笔可成交、人工 9:25 竞价价记录，才能回答"样本内结构能否在
  样本外兑现"。
- 与 M6 的差异是**设计点**：M6 v2 空仓规则（大盘 up 空仓 + 过热空仓）不适用于
  A 线——诊断与门禁预检均显示 up/热 环境最强。S2-6 判定线 A1 **全环境交易**
  （无空仓规则），环境通过并行记账线 A3（热）/A4（up）/B1（弱市）对撞观测。

## 2. A 线语义（冻结）

| 项 | 定义 |
|---|---|
| 首封早 | `ll_first_time` ≤ 111039.0（S2_1 契约冻结中位，与 M6 `is_sel_f4` 同阈值） |
| 题材扩散≥3 | `theme_diffusion_ge3`（概念内涨停数 ≥3，冻结 v2 语义） |
| 封单强 | `limit_amount_ratio` ≥ 当日 eligible 池中位数（`seal_med`；每日横截面，无需锚点） |
| 情绪档 | 当日 eligible 数 冷≤11 / 中 12–19 / 热≥20（冻结锚点 20250116–20260728 q33=11、q66=19） |
| 大盘状态 | `market_state`（近 20 日上证 cum20，±2%，冻结 walk-forward 语义） |

| 线 | 定义 | 角色 |
|---|---|---|
| a1 | 封单强 × 扩散≥3 × 首封早，全环境 | **判定线（默认）** |
| a2 | a1 × 题材领涨 | 并行记账 |
| a3 | a1 × 情绪热 | 并行记账（环境） |
| a4 | a1 × 大盘 up | 并行记账（环境） |
| b1 | 弱市(down/range) × 扩散≥3 × L1 × 首封早 × 封单强 | 并行记账（对照） |

可成交 = eligible ∧ 选择线 ∧ 非一字板（`one_word_t_open=False`，与 S2-5 门禁
判定口径一致）；买入 T 日 `up_limit` 排队、卖出 T+1 开盘（均已封口）。

## 3. 工具与记录

- `scripts/s2_6_daily_signal.py`（只读，0 写库）：复用 `m6_daily_signal` 的
  冻结语义复刻（事件/概念/行情/指数层 + 只读装配），仅在选择层追加 A 线标记
  （`add_a_line_markers` / `apply_selection` 纯函数，16 项离线测试）。
  `--selection a1|a2|a3|a4|b1`（默认 a1）。
- `scripts/verify_s2_6_daily_signal.py`（只读）：契约/哈希/语义/数据库重算
  独立验收。
- 输出：`s26/signals/T_YYYYMMDD.csv`、`s26/daily_log.csv`（信号侧计数，人工
  字段 fillable/filled/exited 留空）；模板 `templates/s26_*.csv`。
- 记录（trades/equity）：`s26/trades.csv` 由 `fill_s2_6_trades.py`（或每日编排
  `run_s2_6_daily.py`）从库预填/回填——`auction_price`=raw_stk_auction(T+1)
  竞价、`exit_date/open_price/exit_price`=daily_price(T+1) 开盘、gross/net=
  open(T+1)/up_limit(T)−1（net 扣 20bp）；`filled` 默认=竞价≤挂单价且非一字板，
  人工列 filled/fill_reason/notes 仅填空保留；`s26/equity.csv` 仍人工记录。
- **V1(2%) 条件退出并行记账（2026-08-17 拍板落地，研究线）**：trades 增
  `cond_hold`（T+1 开盘 ≥ up_limit(T)×1.02 → 1）/`cond_exit_date`（触发=T+2，
  未触发=T+1）/`cond_exit_price`/`cond_gross_return`/`cond_net_return`（触发时
  用 T+2 开盘价，未触发时 ≡ 基准 T+1 开盘卖，net 同扣 20bp）。决策仅用 T+1
  开盘价（9:25 后可判），与 `s2_cond_exit_precheck.py` 的 V1(2%) 同口径；
  T+2 开盘在 T+2 收盘后由 `fill_s2_6_trades.py` 幂等回填。

## 4. 前向判据（与 M6 一致）

1. 判定线 a1 前向：≥40 交易日且 ≥30 笔可成交；
2. 人工 9:25 竞价价记录（竞价 ≤ 挂单价 → 按挂单价买；> 挂单价 → 不追价；
   一字板不挂单）；T+1 开盘价卖出记录；
3. 每 10 个回放交易日生成一次进度汇报（复用 `m6_progress_report.py` 模式，
   若需要可扩展 s26 版）；
4. 并行记账 a2/a3/a4/b1 只记账不判定，用于环境方向的对撞观测；
5. **V1(2%) 条件退出并行记账**（cond_* 列）只记账不判定：T+1 开盘 ≥
   up_limit(T)×1.02 → cond_hold=1（持有至 T+2 开盘卖），否则 cond_hold=0
   （≡ T+1 开盘卖）；40 个交易日（或 ≥30 笔）后按基准 vs 条件退出双口径证据
   决定是否升级为 A线正式退出；
6. 与 M6 冻结线完全并行，互不影响；
6. 记录链：T 收盘 `run_s2_6_daily` 生成 trades 预登记行（exit_date=T+1）→
   T+1 9:25 人工填 filled/fill_reason/notes → T+1 收盘后 `fill_s2_6_trades.py`
   回填竞价/开盘/收益 + cond_hold（触发则 cond_exit_date=T+2）并更新 daily_log
   → T+2 收盘后重跑回填 cond_exit_price/收益（可随时幂等重跑）。

## 5. 离线一致性校验（2026-08-16）

- 冻结候选复算 A 线计数 vs S2-5 门禁计数（差 = 一字板 37 行 + 市场状态边界
  行，方向与量级一致）：
  A1 1152 vs 1126 / A2 103 vs 98 / A3 682 vs 665 / A4 531 vs 516 / B1 554 vs 536。
- 16 项离线测试通过：情绪锚点边界、封单中位（排除 excluded）、is_a1..is_b1
  语义、按选择线覆盖 is_signal（可成交=非一字板）、验收器契约/哈希/语义。

## 6. 运行方式

```bash
# 信号（默认最新交易日，a1 判定线）
venv/bin/python scripts/s2_6_daily_signal.py --database stock_db
# 指定日期/选择线
venv/bin/python scripts/s2_6_daily_signal.py --database stock_db --date 20260814 --selection a4
# 独立验收（用实际输出的 CSV）
venv/bin/python scripts/verify_s2_6_daily_signal.py s26/signals/T_<实际日期>.csv --database stock_db --selection a1
```


## 7. 首次跑批记录（2026-08-16）

- 信号日 20260814（真实最近交易日，冻结窗口外）：pool=61 / eligible=14 /
  a1=1 a2=0 a3=0 a4=1 b1=0 / signals=1；sentiment=中 / market_state=up /
  max_board_height=5；数据库写入 0。
- 独立验收通过（`verify_s2_6_daily_signal.py`）：契约与哈希 / 数据库重算 /
  信号语义全部通过；`transaction_read_only=on`。
- 修复记录：首轮验收器哈希复算失败——工具对内存 float 用 `fmt`（10 位有效
  数字）算哈希，CSV 写浮点全精度字符串，两边不一致。修复 = 工具写 **fmt
  规范化 CSV**（单元格 == 哈希 token）+ 验收器语义检查数值列转 float +
  重算比对两侧 `fmt` 归一；新增 CSV 往返哈希回归测试（17 项全过）。

## 8. 每日编排（run_s2_6_daily，2026-08-16 落地）

- `scripts/run_s2_6_daily.py`（只读，0 写库）：与 `run_m6_daily` 同模式——
  数据新鲜度自检（复用 M6 口径，缺则停）→ 读取 `s26/signals/T_<T>.csv`
  （由 §3 工具生成，a1 判定线）→ 复盘 Excel 追加
  `🎯明日策略·A线速翻倍` / `⏰9：25预案·A线速翻倍` 两 sheet 另存
  `reports/复盘_<T>_专业版_明日策略_A线.xlsx`（不覆盖原复盘，也与 M6 的
  `_明日策略.xlsx` 分开）→ `s26/plans/next_day_<T+1>.md` 速览卡。
- **策略差异标注**：sheet 顶部【策略差异对照】明确 M6 v2（冻结慢线）vs
  S2-6 A线（速翻倍研究线）在定位 / 空仓规则 / 判定线 / 买点 / 卖点 /
  一字板 / 状态上的不同；差异文本为单一事实来源（`DIFF_LINES`），速览卡复用。
- 并行记账：a2/a3/a4/b1 当日计数随【今日概况】逐日记录，只记账不判定；
  a1 判定线信号（可成交 = eligible ∧ a1 ∧ 非一字板）进【信号清单】。
- trades 预登记：编排同时重建 `s26/trades.csv`（全部 A 线信号日，T 的行
  exit_date=T+1，auction/open 待 T+1 收盘后回填）并回填 daily_log 人工列。
- 配套运行手册 `docs/S2_6_RUN_DAILY_RUNBOOK.md`；离线测试
  `tests/test_run_s2_6_daily.py`（10 项）+ `tests/test_fill_s2_6_trades.py`
  （12 项）。
- **双线合并与一键流程**（2026-08-16）：`scripts/merge_strategy_excels.py`
  （纯文件）把 M6 与 A线 两单线明日策略 Excel 合并为
  `复盘_<T>_专业版_明日策略_双线.xlsx`（总览 → M6 两 sheet → A线 两 sheet，
  每 sheet A3 加策略线标注）；`scripts/run_strategy_daily_flow.py` 把
  M6 编排 + A线 信号/验收/编排 + 合并串成一条命令；`run_daily.py` 末尾已
  挂入该流程（allow_fail），日常一条命令即可产出双线明日策略。
- 首次离线冒烟（20260814 真实信号 CSV + 真实复盘 Excel）：a1 信号 1 笔
  （601609.SH 金田股份 L1，应挂单价 10.95），两 sheet 插入「总览」之后，
  原复盘与 M6 产物均未改动。
