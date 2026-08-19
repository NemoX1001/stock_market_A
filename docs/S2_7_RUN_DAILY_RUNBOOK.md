# S2-7 BC1 每日运行手册（2026-08-17）

> 上级设计：`docs/S2_7_FORWARD_DESIGN.md`。本手册只讲“每天怎么跑、怎么记录”。

## 1. 一条命令（推荐）

```bash
cd /home/xin_1001/workspace/stock_data
venv/bin/python run_daily.py <T>
```

`run_daily.py` 会在数据/复盘后自动挂出策略环节（allow_fail）：

`run_m6_daily → verify_run_m6_daily → s2_6_daily_signal →
verify_s2_6_daily_signal → run_s2_6_daily → s2_7_daily_signal →
verify_s2_7_daily_signal → run_s2_7_daily → merge_strategy_excels`

最终三线 Excel：
`reports/复盘_<T>_专业版_明日策略_三线.xlsx`

## 2. 只跑策略环节（数据已就绪时）

```bash
venv/bin/python scripts/run_strategy_daily_flow.py --database stock_db --date <T>
```

可选：
- `--with-run-daily`：先跑 `run_daily.py <T>`（生产入库 + 复盘）。
- `--skip-verify`：跳过三线独立验收（排障时用，正式记录不推荐）。

## 3. S2-7 单线调试

```bash
# BC1 信号（只读，0 写库）
venv/bin/python scripts/s2_7_daily_signal.py --database stock_db --date <T>
# 独立验收
venv/bin/python scripts/verify_s2_7_daily_signal.py s27/signals/T_<T>.csv --database stock_db
# BC1 Excel + 速览卡 + trades 预登记（只读，0 写库）
venv/bin/python scripts/run_s2_7_daily.py --database stock_db --date <T>
# trades 预填/回填（T+1 行情/竞价入库后幂等重跑）
venv/bin/python scripts/fill_s2_7_trades.py --database stock_db
```

## 4. 数据新鲜度

- `run_s2_7_daily.py` 复用 M6 `freshness_check`：缺任一
  `daily_price/index_daily/raw_limit_list_d/raw_kpl_list/
  raw_kpl_concept_cons/raw_stk_auction` 的 T 日数据即停止。
- 先跑 `run_daily.py`（或按 `docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.2 补齐四源），
  再跑策略环节。

## 5. 9:25 人工步骤（BC1）

- 有 `bc1` 信号时，按 `s27/plans/next_day_<T+1>.md` 与
  `⏰9：25预案·题材扩散·大单洗盘线` sheet 逐笔：
  - 竞价 ≤ 挂单价（`up_limit`）且非一字板 → 按挂单价买入。
  - 竞价 > 挂单价 → 不追价。
  - T 日一字板 → 口径不可买，不挂单。
- 把竞价价填进 `s27/trades.csv` 的 `auction_price`；T+1 收盘后跑
  `fill_s2_7_trades.py` 回填开盘价/收益。
- 无信号日：`fill_s2_7_trades.py` 会把当日 `fillable/filled/exited` 补 0。

## 6. 三线 Excel 结构

`reports/复盘_<T>_专业版_明日策略_三线.xlsx`：

`总览 → 🎯明日策略 / ⏰9：25预案（M6 v2）→
🎯明日策略·A线速翻倍 / ⏰9：25预案·A线速翻倍（S2-6 A线）→
🎯明日策略·题材扩散·大单洗盘线 / ⏰9：25预案·题材扩散·大单洗盘线（S2-7 BC1）→ 其余复盘 sheet`

每条线 sheet 的 A3 都有策略线标注；原复盘与三条单线文件均不覆盖，合并幂等。

## 7. 边界与纪律

- 所有 S2-7 工具只读数据库，`transaction_read_only=on`，0 写库。
- BC1 只并行记账，不改 M6 v2 / S2-6 A线；前向判据
  `≥40 交易日 / ≥30 笔可成交 / ≥2 自然月`，到期按 e1–e6 复核。
- `s27/signals/`、`s27/plans/` 不提交；`s27/daily_log.csv`、
  `s27/trades.csv`、`s27/equity.csv` 随 git 提交。
