# M6 每日信号工具（m6_daily_signal）运行手册（2026-08-15）

> 上级契约：`docs/M6_FORWARD_SIM_DESIGN.md` §3.2（T 收盘后生成次日信号清单，
> 工具 `scripts/m6_daily_signal.py`）+ §4（记录表字段）。本工具是 M6 前向模拟
> 的**每日操作件**：只读库、不写生产、不接入 `run_daily.py` 正式产物链。

## 1. 职责与冻结语义

T 收盘后（约 15:30–17:00），输入当日已入库的涨停/题材数据，输出次日信号清单：

- **候选池**：v2 连板梯队语义（`docs/BOARD_LADDER_V2_DESIGN.md`，构建提交
  `99cc8b8`）——U 事件且连板数 N∈[1,4]，按冻结硬条件过滤（主板 / 非 ST /
  上市≥60 日 / 成交额>5 亿 / 非一字板 / 事件层 research_eligible_post_close、
  event_conflict=False、source_gap=False）。
- **选择**：S2 题材领涨（`docs/WALK_FORWARD_S2_DESIGN.md`）——候选属于当日全
  市场 `u_market_share` 最大题材且 `concept_u_rank==1`（`theme_leader`）。
- **空仓过滤**：过热日（当日全市场最高板 `max_board_height>=7`）整日空仓；
  市场状态 `skip=["up"]`（上证近 20 日累计涨幅 ≥2%）。
- **挂单**：`up_limit`（T 日涨停价）= 应挂单价；T 日一字板（open/low 贴近
  up_limit）预标记 `one_word_t_open`，供次日 9:25 人工核对可买性。

v2 构建器绑定冻结研究 CSV（frozen_binding + SHA-256），无法做单日增量；本工具
**直接从生产库表复刻冻结语义**：事件层跑 `sql/limit_event_normalized_v1_source.sql`
（`raw_limit_list_d` × `raw_kpl_list`）+ 冻结 `normalize_record`；概念层读
`raw_kpl_concept_cons` × `raw_kpl_list` + 冻结 `kpl_concept_research` 计算；
行情层读 `daily_price` / `stock_basic` / `index_daily`。复刻一致性已用冻结
候选（20260728）离线核对：`theme_leader` 10/10、`board_streak`/`layer` 全一致。

## 2. 每日操作

```bash
cd /home/xin_1001/workspace/stock_data
# T 收盘后（数据已入库）
venv/bin/python scripts/m6_daily_signal.py --database stock_db --date YYYYMMDD
# 输出：m6/signals/T_YYYYMMDD.csv + m6/daily_log.csv 当日行（信号侧）
# 默认 --date = daily_price 最新交易日
```

信号 CSV 每行 = 当日候选（含不合格行，`excluded`/`exclude_reasons` 说明原因），
关键列：`theme_leader` / `overheat` / `market_state_up` / `is_signal` /
`up_limit` / `one_word_t_open`。**信号 = `is_signal=True` 的行**（合格 & 领涨 &
不过热 & 市场状态非 up），仅判 L1（二板/三板仅记录不判，M6 拍板）。

### 试点验收（首日 / 任何改动后）

```bash
venv/bin/python scripts/verify_m6_daily_signal.py m6/signals/T_YYYYMMDD.csv \
  --database stock_db \
  --frozen-candidates reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038/candidates.csv.gz
```

验收器（只读）独立从库重算并与 CSV 逐行比对（excluded / theme_leader / layer /
board_streak / up_limit / 信号语义），契约与行哈希全查；`--frozen-candidates`
仅当信号日落在冻结窗口（20250116..20260728）时生效，做冻结交叉核对。

## 3. 记录表（人工部分，M6 §4）

- `m6/trades.csv`：每笔一行（成交与未成交都记）。T+1 09:25 填 `auction_price`
  与 `filled`/`fill_reason`（一字板不可买/排队未成/其他）；T+1 开盘填
  `open_price`（卖出价）；`gross_return`/`net_return` 按真实成交价 + 20bp 成本。
- `m6/daily_log.csv`：信号侧由工具写入（pool/eligible/theme_leaders/signals/
  signals_sel_f4/overheat_skip/market_state/max_board_height）——`signals` 为
  main 判定线信号数，`signals_sel_f4` 为 sel_f4 并行记账信号数；人工补
  `fillable`/`filled`/`exited`/`notes`。
- `m6/equity.csv`：与 dry-run 同构的双槽净值/回撤日线（按真实成交价回放）。
- 模板：`templates/m6_trades.csv` / `templates/m6_daily_log.csv` /
  `templates/m6_equity.csv`；首日用模板初始化 `m6/` 目录。
- **版本管理**：`m6/signals/` 由工具自动生成且可复现 → 已加入 `.gitignore`；
  `m6/daily_log.csv` / `m6/trades.csv` / `m6/equity.csv` 含人工 9:25 记录
  （不可复现的第一手证据）→ 纳入 git 跟踪，随 M6 逐日提交。

## 5. 试点验收记录

- 2026-08-15（信号日 20260728，冻结窗口末日）：`m6_daily_signal.py` + 独立验收
  通过——pool=62 / eligible=4 / theme_leaders=10 / signals=1，与冻结候选
  （99cc8b8，20260728）一致；信号 = 600775.SH 南京熊猫（L2），按 M6 冻结配置
  L1 判、二/三板仅记录 → 当日无可交易 L1 信号（记录为空仓日）；
  max_board_height=6 / market_state=down / overheat_skip=0；数据库写入 0。

## 6. 数据质量与边界

- 输入依赖当日 `raw_limit_list_d` / `raw_kpl_list` / `raw_kpl_concept_cons`
  已入库且可得性质量符合各表画像（事件层源 SQL 口径）。数据缺失日按登记簿记录，
  不计入 M6 样本。
- 本工具产出的是**决策清单**，不是交易指令；真实成交以次日 9:25 竞价为准。
- 不调参、不事后挑线；M6 期间冻结配置只读（`docs/M6_FORWARD_SIM_DESIGN.md` §1）。
