# walk-forward S2+选择层×退出口径升级 设计（S2-2：T+1 开盘卖主判定线，2026-08-15）

> 上级契约：`docs/WALK_FORWARD_S2_1_EVIDENCE.md`（S2+选择层：L1 sel_f4 e1-e6 全过、
> sel_f6 成交层否定；§5 待拍板② t1_open_exit 是否升主口径）、
> `docs/S2_INTERACTION_U1_EVIDENCE.md`（A 级 5 特征）、
> `docs/BOARD_LADDER_SWEEP_DESIGN.md`（清扫登记簿 U1）、
> `docs/WALK_FORWARD_S2_DESIGN.md` / `schemas/walk_forward_s2.json`（S2 引擎冻结件，
> 只扩展不修改）。
> 状态：设计定稿（2026-08-15，用户拍板把 T+1 开盘卖升为正式判定线），契约
> `schemas/walk_forward_s2_2.json`。
> 本层只读、不写生产库、不接入 `run_daily.py`；纯离线，沙箱内可复现。

## 1. 定位与动机

- S2_1 结论：L1 sel_f4（首封早）e1–e6 全过（+1.14%/PF 1.618/回撤 −17.6%）成为
  清扫以来首个 M6 候选；但**退出口径仍是 S2 主口径（T+1 收盘卖 + 3% 盘中止损）**。
- t1_open_exit（T+1 开盘卖、无盘中止损）作为描述性对照线在 S2/S2_1 中持续显著强于
  主口径（L1：+1.44% vs +0.63%，PF 3.68 vs 1.34，回撤 −8.6% vs −29.6%），且可成交
  笔数更多（130 vs 107）——符合打板股 T+1 高开兑现 + 规避日内回落/止损被洗的逻辑。
- **本引擎（S2-2）按用户拍板把退出口径升级为主判定口径**：main/sel_f6/sel_f4
  （含 `sel_f4 × T+1 开盘卖` 组合线）全部以 T+1 开盘卖判 e1–e6，用正式门禁
  独立检验"PF 3.68 是否有水分"；原主口径降为 `t1_close_exit` 描述性对照线复现，
  保证与 S2/S2_1 基线可逐行对比。
- 诚实声明：这是"先看到描述性好、再升为主口径"的事后选择，因此本引擎**不调参、
  不事后挑线**，只把出口常数翻转后重判门禁；若 6/6 通过，仍需 M6 前向模拟
  （真实未来数据）最终确认。

## 2. 冻结绑定与输入

| 项 | 值 |
|---|---|
| 候选池 | v2 冻结 `reports/board_ladder_v2_dry_run_20250116_20260728_99cc8b861226_20260812_122038/`（manifest `430742fc...b5279`，冻结提交 `99cc8b8`），与 S2/S2_1 完全一致 |
| 池子集 | `theme_leader==True`（1,198 行，eligible 334） |
| 选择层阈值 | U1 冻结中位（sel_f6 `limit_amount_ratio>=0.055595` / sel_f4 `ll_first_time<=111039.0`），同 S2_1，验收器从冻结 CSV 重算交叉核对 |
| 日行情/指数 | `stock_db` 只读 SQL（`daily_price`/`index_daily`），与 S2 一致 |
| 上游证据 | `docs/WALK_FORWARD_S2_1_EVIDENCE.md`（S2+选择层验收，提交 `ee413b9`） |

## 3. 出口与线结构（唯一升级点）

| 线 | 出口 | 候选掩码 | 判门禁 |
|---|---|---|---|
| main | **T+1 开盘卖（无盘中止损）** | 合格且不过热 | ✅ e1–e6 |
| sel_f6 | **T+1 开盘卖** | main + 封单强 | ✅ e1–e6 |
| sel_f4 | **T+1 开盘卖** | main + 首封早 | ✅ e1–e6 |
| no_overheat | **T+1 开盘卖** | 仅合格（不过热过滤） | ❌ 描述 |
| t1_close_exit | T+1 收盘卖 + 3% 盘中止损（原 S2 主口径复现） | 合格且不过热 | ❌ 描述 |

- 执行其余纪律完全复用 S2：T 日 up_limit 排队买入、双槽、成本 20bp、市场状态
  空仓 `skip=["up"]`、熔断、对称 adj（U13）；一字板不可买/无 T+1 价格/公司行动/
  无 T 日涨停价 → 不可成交，与 S2 同。
- 出口分支实现于 `walk_forward_s2_2.py` 的 `_simulate_s2_account_v2`（拷贝自
  `walk_forward_s2._simulate_s2_account_v1`，仅反置出口分支：
  `line == "t1_close_exit"` → 止损/收盘卖，其余 → 开盘卖）；S2/S2_1 冻结模块
  **不改一字**，冻结件哈希保持可复验。
- sel_f2（top3）维持退化登记：题材领涨合格行 334/334 蕴含 top3。

## 4. 判定与退出

- **通过** = 某条门禁线（重点 sel_f4 × 开盘卖组合）L1 可成交层 e1–e6 全过且相对
  t1_close_exit 对照（原主口径）有增量 → 该配置取代 S2_1 候选，成为 M6 前向模拟
  冻结首选（仍需用户拍板 M6 流程本身）。
- **部分通过** = e3 已过但 e4/e5 等仍有缺 → 记录证据，比较 sel_f4 在两种出口下的
  门禁差异，结论回填出口决策登记簿。
- **全不过** = 开盘卖在正式门禁下不成立（PF 3.68 有水分）→ 维持 S2_1 sel_f4
  （收盘+止损出口）为 M6 候选，登记"出口升级否定"结论。
- 诚实边界：阈值常数全样本冻结；每层每线独立账户不合并资金；可成交口径会因
  出口价格可得性变化（开盘价几乎恒可得，预计可成交笔数≥原主口径）；不调参、
  不事后挑线。

## 5. 产物与验收

- 构建器 `scripts/run_walk_forward_s2_2_dry_run.py`（只读，工作树干净校验 +
  冻结绑定 + audit/manifest 0 写库）；输出 7 张 CSV 与 S2_1 同构（grain 相同，
  `t1_close_exit` 取代 `t1_open_exit` 线）。
- 验收器 `scripts/verify_walk_forward_s2_2_dry_run.py`：逐行哈希/业务键/选择层重放
  （含冻结 CSV 中位交叉核对）/撮合熔断（出口不变量：main/sel_f6/sel_f4/
  no_overheat 可成交行必须 `d1_open`；t1_close_exit 必须 `d1_close`/`stop_loss`）/
  净值/门禁重算/trades×pool 交叉核对，不信任清单声明。
- 离线测试 26 项（模块 11 + 验收器 15），与 S2/S2_1 全量 89 项回归全过。
- 流程：短区间冒烟（8 交易日）→ 全区间 dry-run → 独立只读验收 → 证据回填
  `docs/WALK_FORWARD_S2_2_EVIDENCE.md`。
