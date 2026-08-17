# M6 每日编排运行手册（run_m6_daily）（2026-08-16）

> 上级契约：`docs/M6_FORWARD_SIM_DESIGN.md` §3（T 收盘决策 → T+1 开盘卖）与
> §3.5（9:25 预案表）。本工具把 M6 每日流程收敛为**一键编排**：T 收盘后
> `run_daily.py` 手工补完当日数据，运行本工具即产出“明日策略 + 9:25 预案”。

## 1. 职责与输入输出

只读库（数据库写入 0 行）；不接入 `run_daily.py` 正式产物链（不修改任何生产
产物）。输入：T 日数据已在库（四源 + 行情/指数）。输出：

| 产物 | 说明 |
|---|---|
| `m6/signals/T_<T>.csv` | 信号清单（与 `m6_daily_signal` 同源，main_l1_f4 判定线；无候选日不生成） |
| `m6/daily_log.csv` | T 日信号侧记录（含市场状态/过热/信号数；空仓原因写入 notes） |
| `m6/trades.csv` | 全部信号日的预登记行重建（T 的信号行 `exit_date=T+1`，`auction_price`/`open_price` 待 T+1 收盘后回填） |
| `reports/复盘_<T>_专业版_明日策略.xlsx` | 原复盘追加 `🎯明日策略`/`⏰9：25预案` 两 sheet 另存；**不覆盖**原 `复盘_<T>_专业版.xlsx` |
| `m6/plans/next_day_<T+1>.md` | 速览卡（T+1=下一交易日；来源：库内下一交易日 / Tushare 交易日历 / 周历估算回退） |

## 1.5 日常用法（2026-08-16 起：双线合并）

`run_daily.py` 已自动带出策略环节（`run_strategy_daily_flow.py`）：M6 明日策略
（本手册）+ A线 明日策略 合并为单文件 `复盘_<T>_专业版_明日策略_双线.xlsx`
（总览 → M6 两 sheet → A线 两 sheet，每 sheet 顶部有策略线标注）。仍可单独运行
本工具产出 M6 单线文件 `复盘_<T>_专业版_明日策略.xlsx`。

## 2. 每日操作

```bash
cd /home/xin_1001/workspace/stock_data
# ① T 收盘后：run_daily 手工补完数据（并生成复盘 Excel export_report）
# ② 一键编排（默认 T = daily_price 最新交易日）
venv/bin/python scripts/run_m6_daily.py --database stock_db
# ③ 独立验收（推荐每次跑完都做）
venv/bin/python scripts/verify_run_m6_daily.py --date <T> --database stock_db
```

### 2.5 一键流程（推荐日常用法）

`scripts/run_m6_daily_flow.py` 把「复盘 Excel → 明日策略 → 独立验收」串成一条
命令（只做编排，不修改任何脚本实现；M6 环节数据库写入 0）：

```bash
# 默认：假定用户已手动跑过 run_daily（复盘 Excel 已生成）
venv/bin/python scripts/run_m6_daily_flow.py --database stock_db --date <T>
# 或：让流程自动先跑 run_daily（生产入库 + 复盘 Excel，正式入口；需显式 --date）
venv/bin/python scripts/run_m6_daily_flow.py --database stock_db --date <T> --with-run-daily
# 跳过独立验收（不推荐）
venv/bin/python scripts/run_m6_daily_flow.py --database stock_db --date <T> --skip-verify
```

未传 `--date` 时默认取 `daily_price` 最新交易日；`--with-run-daily` 需显式
`--date`。若 `run_m6_daily` 报“数据未就绪”，先补齐四源
（`limit_list_d`/`kpl_list`/`kpl_concept_cons`/`stk_auction`）后再跑。

- `--date YYYYMMDD`：指定信号日（默认最新交易日；历史日重跑/补跑可用）。
- `--selection main_l1_f4|main|sel_f4`：判定线（默认 main_l1_f4=M6 v2 冻结；
  main=旧 v1 题材领涨全层；sel_f4=全层+首封早并行记账）。
- 空仓日（市场状态 up / 过热 / 无信号 / 无候选）：信号清单可能不生成，但
  Excel 两 sheet 与速览卡照常产出并写明空仓原因，`daily_log` 记录 0 信号。

## 3. 数据新鲜度自检（缺则停）

启动即检查以下表均有 `trade_date = T` 的数据，任一缺失直接报错退出
（提示先跑 `run_daily` 补齐）：`daily_price` / `index_daily` /
`raw_limit_list_d` / `raw_kpl_list` / `raw_kpl_concept_cons` /
`raw_stk_auction`；另检查 `stock_basic` 非空。事件层预检发现源数据缺失
（`data_gap`，如 `limit_list_d` 缺日）同样停止，避免产出不可信清单。
四源每日补齐链路（dry-run → prepare → backup → publish）**已并入
`run_daily.py <T>` 自动执行**（幂等、行数自动勾稽）；需要手动/历史回填时，命令
模板见 `docs/S2_6_RUN_DAILY_RUNBOOK.md` §2.2（与 A线共用同一数据前置）。

## 4. T+1 9:25 人工步骤（速览卡/Excel 预案 sheet 已列分支）

- 09:15–09:25：打开 `复盘_<T>_专业版_明日策略.xlsx` 的 `⏰9：25预案` sheet
  或 `m6/plans/next_day_<T+1>.md`。
- 逐笔按 §3.5 分支执行：竞价价 ≤ 挂单价且非一字板 → 按挂单价买入；
  竞价价 > 挂单价 → 不追价；T 日一字板 → 不挂单。
- 竞价价填回 `m6/trades.csv` 的 `auction_price`（T+1 收盘后再跑
  `run_m6_daily.py` 会自动回填竞价/开盘/收益，人工列 `filled`/`fill_reason`/
  `notes` 仅填空保留）。

## 5. Excel 融合说明

- 追加方式：用 openpyxl 加载原 `复盘_<T>_专业版.xlsx`，新增两 sheet
  （`🎯明日策略`、`⏰9：25预案`），另存为 `复盘_<T>_专业版_明日策略.xlsx`；
  原文件保持不变（sheet 名含全角冒号 `：`，Excel 不允许 sheet 名含半角 `:`）。
- 幂等：重复运行会先删除同名 sheet 再重建，不会叠加。
- `🎯明日策略`：T/T+1、市场状态、过热、最高板、题材领涨、信号数 + 信号行
  （ts_code/名称/层/连板/应挂单价/一字板/sel_f4/预案）。
- `⏰9：25预案`：全局分支（up/过热/无信号 → 空仓）+ 单笔分支（竞价 vs 挂单价）
  + 信号速查表。

## 6. 速览卡（m6/plans/next_day_<T+1>.md）

- 文件名以 T+1 交易日命名；T+1 日期来源优先级：库内下一交易日（回补场景）→
  Tushare 交易日历（联网）→ 周历估算（离线回退，卡内标注“节假日请以实际
  交易日历为准”）。
- 内容：数据截至 T、市场状态/过热/最高板/信号数、信号表（含应挂单价与预案）、
  9:25 检查清单；空仓日只显示一行空仓说明与“无挂单操作”。

## 7. 边界与诚实声明

- 产物是**决策清单/预案**，不是交易指令；真实成交以次日 9:25 竞价为准
  （M6 §1/§3.5 口径 A：买=理论挂单价、卖=T+1 开盘）。
- 信号 CSV 与速览卡属可复现产物：`m6/signals/`、`m6/plans/` 已入
  `.gitignore`；`m6/trades.csv`/`m6/daily_log.csv` 含人工 9:25 记录 →
  纳入 git 跟踪随 M6 逐日提交。
- `limit_list_d` 缺口日（20260729–20260813）发布方式仍待拍板，拍板前该类
  日 `run_m6_daily` 按“数据不完整”停止，不在 `daily_log` 记伪信号。
