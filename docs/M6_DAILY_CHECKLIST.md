# M6 前向模拟 每日操作清单（2026-08-16）

> 上级契约：`docs/M6_FORWARD_SIM_DESIGN.md`（§3 每日流程、§3.5 9:25 预案表、
> §2 判据）、`docs/M6_RUN_DAILY_RUNBOOK.md`（run_m6_daily 运行手册）、
> `docs/M6_DAILY_SIGNAL.md`（信号工具与记录表）。本清单是 M6 期间**逐日执行件**：
> 每天照做，每 10 个回放交易日向用户汇报一次。

## 0. 冻结配置（每天核对，M6 期间只读不改）

| 项 | 冻结值 |
|---|---|
| 判定线 | **main_l1_f4 = L1 题材领涨 + 首封早（F4，ll_first_time≤11:10:39）**；旧 v1 main（题材领涨全层）与 sel_f4 仅并行记账 |
| 层 | **L1 判门禁**；L2/L3 只记录不判 |
| 买入 | T 日 `up_limit`（理论挂单价），T 日一字板不可买 |
| 卖出 | **T+1 开盘卖**（无盘中止损） |
| 成本 | 20bp（net = gross − 0.002） |
| 空仓 | 市场状态 `up`（近 20 日上证累计 ≥2%）整日空仓；过热日（最高板 ≥7）空仓 |
| 口径 | `gross = open(T+1)/up_limit(T) − 1`；9:25 竞价只做成交率/g6 校验，**不做真实成交路径** |

## 1. T 收盘后（约 15:30–17:00）

1. **四源入库确认**：`limit_list_d` / `kpl_list` / `kpl_concept_cons` /
   `stk_auction` 当日（T）数据由 **`run_daily.py <T>` 自动补齐**（2026-08-17
   起并入，幂等；kpl_list 最晚约 22:30 出数据，建议 22:30–23:00 跑）。
   缺任一源时 `run_m6_daily` 会停并报“数据未就绪”；缺日应急见 §1.1。
2. **run_daily.py（手动，一键闭环）**：四源发布链 → 行情/估值/连板入库 →
   生成复盘 Excel `reports/复盘_<T>_专业版.xlsx` → 三线策略 → A线 trades 回填
   （`<T>` 可留空，自动推断最近已收盘交易日，2026-08-18 起）。
3. **一键编排 + 独立验收**：

   ```bash
   cd /home/xin_1001/workspace/stock_data
   venv/bin/python scripts/run_m6_daily_flow.py --database stock_db [--date T]
   ```

   等价于 `run_m6_daily` + `verify_run_m6_daily`；`--with-run-daily --date T`
   可连 `run_daily` 一起执行（生产正式入口）。
4. **核对输出**：
   - 明日策略 Excel：`reports/复盘_<T>_专业版_明日策略.xlsx`
     （追加 `🎯明日策略` / `⏰9：25预案` 两 sheet，原复盘未被覆盖）
   - 速览卡：`m6/plans/next_day_<T+1>.md`
   - 信号清单：`m6/signals/T_<T>.csv`（无候选日不生成）
   - 台账：`m6/daily_log.csv` 出现 T 行
   - 验收输出必须含 `run_m6_daily 每日编排独立验收通过`
5. **空仓日确认**：Excel/速览卡显示空仓原因（市场状态 up / 过热日 / 无信号 /
   无候选），`daily_log` 记录 0 信号，`trades.csv` 无 T 日行。

### 1.1 四源缺口应急（kpl_list 偶发缺日）

完整流程见 `docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.2.1。要点：
- kpl_list 缺日时**当晚 ≤3 次重试**（红线拒绝静默空分区）；
- **次日 9:25 前**再跑一次 `venv/bin/python run_daily.py <T>`（幂等，若源端
  补发前日数据则当日预案仍可用）；
- 次日仍空 → **`data_gap` 登记**（`m6/s26/s27/daily_log.csv` notes 写
  “kpl_list 缺日（data_gap）”，`CHANGELOG.md`/`PROJECT_STATUS.md` 留档），
  当日三线策略按设计停止，不产伪信号、不计入样本、不绕过红线。

## 2. T+1 09:15–09:25（人工，唯一必须手工的环节）

1. 打开 `⏰9：25预案` sheet 或速览卡，逐笔按分支表执行：

   | 分支（T+1 09:25 竞价后） | 动作 |
   |---|---|
   | 竞价价 ≤ 挂单价 且 T 非一字板 | 按挂单价买入（`trades.filled=1`） |
   | 竞价价 > 挂单价（跳空/一字板） | **不追价**（`filled=0`，记录原因） |
   | T 日一字板 | 冻结口径不可买，不挂单 |
   | 竞价缺失/停牌等 | 9:25 记录后复核 |

2. **记录**：每笔竞价价填入 `m6/trades.csv` 的 `auction_price`；人工列
   `filled` / `fill_reason` / `notes` **仅填空**，不覆盖预填默认。

## 3. T+1 开盘后

- 不用手工记开盘价：T+1 收盘后重跑编排自动从库回填
  `open_price` / `gross_return` / `net_return`。
- 若 T+1 停牌/异常，在 `notes` 注明。

## 4. T+1 收盘后

- 再次运行 `run_m6_daily_flow.py`（或 `fill_m6_trades.py`）→
  `auction_price` / `open_price` / `gross` / `net` 自动回填，
  `daily_log` 的 `fillable` / `filled` / `exited` 同步回填。
- 核对 `trades.csv`：`filled=1` 且有 `gross/net`；`filled=0` 有 `fill_reason`；
  无未回填的 `auction_price` 空白行（除非人工挂了“待记录”）。

## 5. 周末 / 节假日

- 无操作；T+1 由下一交易日顺延（速览卡文件名以库/Tushare 交易日历为准）。

## 6. 汇报节奏与判据（M6 §2）

- **每 10 个回放交易日汇报一次**：日历天数 / 信号数 / 可成交笔数 / main 前向
  指标（mean / PF / 盈亏比 / 回撤）与 g6 偏差预检。
- **半自动汇报工具（2026-08-16 起）**：`venv/bin/python scripts/m6_progress_report.py`
  （只读本地文件，0 写库、不连库）一条命令输出标准汇报——回放交易日 / 日历
  自然月 / 信号数（main/sel_f4）/ 可成交与已退出笔数 / main 前向指标 / 判据
  进度（e1–e6 + 还差多少）/ g6 偏差预检 / 低位弱势观察标记统计。每满 10 个
  回放交易日跑一次并把输出贴给 Codex 汇总。
- 触发任一失败判据即停并写证据：前向 40 交易日后任一 e1–e6 未过；g6 偏差
  超阈值（成交率偏差 >10pp、单笔价格偏差均值 >1%、净收益口径重算后 e1≤0）；
  连续 3 个自然月无可成交信号且无进展说明。
- 通过判据（才能讨论真实资金）：日历 ≥2 个自然月、回放交易日 ≥40、可成交
  ≥30 笔、前向复算 e1–e6 全过、g6 ≤ 阈值。

## 7. 每日验收红线（违规即停）

- M6 所有工具数据库写入必须为 **0**（只读事务，验收输出 `transaction_read_only=on`）。
- 不修改冻结配置（判定线/层/口径/成本/过滤/空仓规则）。
- 不调参、不事后挑线、不补造人工记录。
- 数据缺失日按登记簿记录，**不计入样本**；缺口期（20260729–20260813）已整段
  重发闭合（`docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §11），此后单日缺源
  照登记簿处理。

## 8. 快捷命令速查

| 动作 | 命令 |
|---|---|
| 每日一键（编排+验收） | `venv/bin/python scripts/run_m6_daily_flow.py --database stock_db` |
| 连 run_daily 一起 | `venv/bin/python scripts/run_m6_daily_flow.py --database stock_db --date T --with-run-daily` |
| 只做编排 | `venv/bin/python scripts/run_m6_daily.py --database stock_db` |
| 只做验收 | `venv/bin/python scripts/verify_run_m6_daily.py --date T --database stock_db` |
| 补回填（T+1 收盘后） | `venv/bin/python scripts/fill_m6_trades.py --database stock_db` |
| 单日信号复核 | `venv/bin/python scripts/verify_m6_daily_signal.py m6/signals/T_<T>.csv --database stock_db` |
| 窗口外重放（研究） | `venv/bin/python scripts/fill_m6_trades.py --database stock_db --window START END` |

## 9. 记录文件一览

| 文件 | 内容 | 版本管理 |
|---|---|---|
| `m6/signals/T_<T>.csv` | 每日信号清单（可复现） | `.gitignore` |
| `m6/plans/next_day_<T+1>.md` | 明日策略速览卡（可复现） | `.gitignore` |
| `m6/trades.csv` | 每笔信号预登记 + 人工 9:25 记录 | git 跟踪，随 M6 逐日提交 |
| `m6/daily_log.csv` | 每日信号/成交台账（含人工字段） | git 跟踪，随 M6 逐日提交 |
| `reports/复盘_<T>_专业版_明日策略.xlsx` | 复盘 Excel 追加版 | `.gitignore`（`*.xlsx`） |
| `m6/equity.csv` | 净值/回撤日线（模板，M6 结束时按真实成交价回放） | 按需启用 |

## 10. 漏跑 / 忘跑补救（随时可补，幂等）

> 原则：M6 全部工具按 `--date T` 可指定任意历史交易日，只读库、幂等重跑，
> 补跑结果与当日跑完全一致（不改变样本口径，不做事后挑线）。

| 漏了什么 | 补救命令（按顺序） |
|---|---|
| 只漏 M6 编排（run_daily 已跑、四源已全） | `venv/bin/python scripts/run_m6_daily_flow.py --database stock_db --date T`（编排+验收一条命令，补出信号/预案/Excel/台账） |
| run_daily 也没跑 | 先手动补 `venv/bin/python scripts/run_daily.py T`（生成复盘 Excel），再执行上一行；或直接 `run_m6_daily_flow.py --date T --with-run-daily` 连跑 |
| 四源有缺（如 kpl_list 单日缺） | 当晚 ≤3 次重试；次日 9:25 前 `venv/bin/python run_daily.py T` 再试（幂等）；仍空按 §1.1 登记 data_gap。整段缺口参考 `docs/LIMIT_LIST_D_PUBLICATION_RUNBOOK.md` §11（2026-08-16 整段重发先例），补完再执行第 1 行 |
| 9:25 人工环节漏记（T+1 早盘竞价） | 无法事后补录；该笔按“竞价缺失→人工复核”分支处理，在 `m6/trades.csv` 的 `notes` 注明，**不补造人工记录** |

- 补跑纪律：不改判定线/口径/成本/过滤/空仓规则；不调参、不事后挑线。
- 无法补救（该日数据已永久缺失）→ 按登记簿记录缺口日，**不计入 M6 样本**（同 §7）。
- 只要 T 收盘后四源仍在发布窗口内（通常 T+1 收盘前），T 日 M6 产物可 100% 复现；
  20260814 已于 2026-08-16 用第 1 行命令正式补跑并通过独立验收（signals=0、
  market_state=up 空仓日，DB 写入 0）。
