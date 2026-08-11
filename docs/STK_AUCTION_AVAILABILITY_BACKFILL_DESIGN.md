# `stk_auction` 竞价 `available_at` 历史回填设计（D6 修订，v1.1 数据能力版本）

> 状态：设计定稿（D6-1–D6-4 于 2026-08-10 按建议全部 A 拍板；2026-08-11 隔离
> 测试库演练第 3 轮收口通过、生产发布完成，`run_id` `fa3d940e-…`，双轨验收通过）。
> 工具链已实现并通过 30 项离线测试（2026-08-10，全量 313 项通过）。执行手册：
> `docs/STK_AUCTION_AVAILABILITY_RUNBOOK.md`（§8 已固化演练与生产记录）。
> 拍板依据：V1.1-D1=A（2026-08-10，无异议）。
> 上级契约：`docs/STK_AUCTION_BACKFILL_DESIGN.md`、`docs/STK_AUCTION_RESEARCH_V1.md`、
> `docs/WALK_FORWARD_V1_EVIDENCE.md`、`docs/FIRST_BOARD_SCORING_V1_DESIGN.md` §10。
> 本文是对 D6（2026-08-09 拍板“保持 unknown，竞价仅事后诊断”）的显式修订：仅解锁
> “历史竞价数据盘中可得性”，不改变原始竞价数值、不改变 v1 评分特征与权重、不接入
> `run_daily.py`。

## 1. 目标与边界

目标：把已发布的 `raw_stk_auction` 历史行（20250116–20260806，376 日 / 2,908,410 行，
空日 0）的质量语义从“当时是否可得未知”升级为“按 Tushare 官方文档承诺可得”，从而允许
后续 v1.1 特征集版本把竞价字段（高开幅度、竞价成交额、量比、换手）用于 9:30 买入决策。

边界：

- 只更新 `raw_stk_auction` 的溯源列 `availability_quality` 与 `available_at`；数值列与
  `source_row_hash` 一律保持原值；
- 只读计划 + 隔离演练 + 生产 dry-run + 正式发布 + 按 `run_id` 回滚，全链路对齐
  `kpl_concept_cons` / `stk_auction` 发布先例（无 `--apply` 默认回滚）；
- 不改变 `kpl_concept_cons`、`limit_event_normalized`、首板评分 v1 与 walk-forward v1
  已冻结产物（作为基线保留）；
- 持续采集（`run_daily.py` 接入）仍不在本版本范围；当日新采行后续按
  `availability_quality='observed'` + 实测 `available_at` 标记（与研究层 §7 预留一致）。

## 2. 依据与风险

依据：

- Tushare 官方文档：`stk_auction` 为 9:25 最终集合竞价结果，约 9:26–9:29 可取得
  （回补设计 §1/§7 已登记，2026-07-28 只读探针验证接口可用）；
- 本回填是“规则/文档依据”声明，不是“当时实测可得”声明。

风险与缓解：

| 风险 | 缓解 |
|---|---|
| 规则声明 ≠ 实测：个别交易日数据源延迟，9:29 前未取到 | `availability_quality` 用 `documented`（规则依据）而非 `observed`（实测），与未来持续采集行区分；回测口径明确披露；真实前向模拟以人工 9:25 竞价记录为唯一执行反馈源（§10.5），偏差持续超阈值按 §10.2(2) 触发 |
| 数据源权限/字段口径变化 | 发布前重新只读探针验证；字段集合、单位、代码语义与原始发布验收一致才发布 |
| 部分回填造成口径分裂 | 强制全表一次性回填：发布前断言 0 行非 `unknown`；回填后断言 0 行 `unknown` 残留 |
| 与 v1 已冻结研究层断言冲突 | 同一版本内同步放宽研究层断言与 `decision_time_policy`（见 §6），并重跑研究层 dry-run 做验证；v1 旧产物保留为基线 |

## 3. 取值口径（待拍板 D6-1/D6-2，见 §9）

- `available_at = trade_date 09:29:00 Asia/Shanghai`（TIMESTAMPTZ）：取“9:26–9:29 可得”
  窗口的保守末端。理由：PIT 安全要求声明“数据至迟在 T 时可得”；T=09:29 早于 9:30
  连续竞价买入时点，且比 T=09:26 更保守，不夸大可得性。
- `availability_quality = 'documented'`：符合建表 CHECK 枚举
  `('observed','documented','inferred','unknown')`，语义为“依据官方文档承诺”，区别于
  `observed`（实测）与 `unknown`（未知）。
- 每行同值，不带 per-row 差异；`history_quality` 保持 `documented_history` 不变。

## 4. 变更对象与量级

| 项目 | 值 |
|---|---|
| 表 | `raw_stk_auction`（生产 `stock_db`） |
| 行数 | 2,908,410（20250116–20260806，376 日，空日 0） |
| 变更列 | `availability_quality`: `unknown` → `documented`；`available_at`: `NULL` → `09:29:00+08` |
| 不变列 | 全部数值列、`ts_code`、`trade_date`、`source_row_hash`、`ingest_run_id`、`fetched_at`、`source_endpoint`、`history_quality` |
| 发布前断言 | 全表 `availability_quality='unknown' AND available_at IS NULL`（异常 0 行） |
| 发布后断言 | 全表 `availability_quality='documented' AND available_at = trade_date 09:29:00+08`（异常 0 行） |

## 5. 工具链（只读 + 三重确认，无 `--apply` 默认回滚）

按 `kpl_concept_cons` / `stk_auction` 发布先例新增 7 个文件（共享模块 + 5 个 CLI
工具 + 验收 SQL，命名前缀 `stk_auction_availability`；2026-08-10 已实现并通过 30 项
离线测试，全量 313 项通过）：

1. `scripts/prepare_stk_auction_availability_plan.py`：只读生成发布计划 JSON
   （绑定 Git 提交与脚本/契约 SHA-256、行数、日期范围、目标值），预计写入
   `raw=2908410`、`runs=1`；数据库写入 0；
2. `scripts/backup_stk_auction_availability_target.py`：发布前备份受影响行
   （`trade_date`、`ts_code`、`availability_quality`、`available_at`、`source_row_hash`、
   `history_quality`），目标区间当前必须全 `unknown`；数据库写入 0；
3. `scripts/publish_stk_auction_availability.py`：默认 dry-run（同事务 UPDATE 后回滚），
   `--apply --confirm-target stock_db --confirm-rows 2908410` 才正式写入；同事务写运行
   台账（`run_id`，`run_mode='backfill'` + `source_parameters.operation=
   'availability_quality_backfill'`，沿用既有枚举不新增 schema 迁移）；
4. `scripts/rollback_stk_auction_availability.py`：按发布回执 `run_id` 精确回滚
   （恢复 `unknown`/`NULL` 并删除本回填运行台账记录，仅异常时单独授权，默认整事务
   回滚）；
5. `sql/validate_stk_auction_availability.sql`：独立只读验收（§4 发布后断言：运行台账、
   行数、业务键、日期边界、0 行 `unknown` 残留、`documented` 全量、`available_at`
   逐行规则一致、`source_row_hash` 格式、`history_quality` 保持）；
6. `scripts/verify_stk_auction_availability.py`：独立只读验收器——从备份 CSV 与库表
   流式逐行复算（业务键、`source_row_hash` 未变、`documented`、`available_at` 规则），
   不信任清单声明，绑定冻结提交；数据库写入 0。

流程（对齐既有先例）：

1. 隔离测试库 `stock_db_stk_auction_availability_test_YYYYMMDD`：`createdb` → 用既有
   `stk_auction` 发布产物灌入 → 自建计划与备份 → dry-run → 正式发布 → 独立验收
   （`expected_rows=2908410`）→ 回滚 → `unknown=2908410` 确认恢复；
2. 生产：生成计划 → 目标备份 → 生产 dry-run（回执 `rolled_back`）→ 正式发布
   （三重确认）→ 独立只读验收（`verify_*` + psql 双轨）→ 登记
   CHANGELOG/PROJECT_STATUS/TECHNICAL_INDEX。

## 6. 研究层联动（同一版本内，仅能力解锁）

- `scripts/build_stk_auction_research_dry_run.py` 输入断言由
  “`availability_quality='unknown' AND available_at IS NULL`”放宽为
  “`availability_quality='documented' AND available_at IS NOT NULL`”（历史行）与
  “`availability_quality='observed' AND available_at IS NOT NULL`”（未来持续采集行）；
  任一不符直接拒绝；
- `schemas/stk_auction_research_v1.json` 的 `decision_time_policy` 更新为
  `historical_default='pre_open'`、`eligible_pre_open=true`、`eligible_intraday=false`、
  `eligible_post_close=true`、`pit_safe_historical_claim=true`（依据为 documented 规则，
  audit 注明规则依据与探针证据）、`observed_forward_required_for_pit_claim=false`
  （规则依据声明已满足 PIT 需要；前向模拟人工记录仍为 §10.5 唯一执行反馈源，作为
  纪律校准而非 schema 阻断）；
- 重跑研究层全区间 dry-run（新冻结提交）→ 独立验收：输出行内容不变，仅
  `decision_time_scope` 由 `post_close_only` 翻转为 `pre_open`、`eligible_pre_open`
  翻转为 true；该产物是 v1.1 特征集版本的输入；
- 本版本不新增/修改任何评分特征与权重（单变量纪律 §10.3：维度 = 竞价数据盘中可得性）。

## 7. 决策时点与未来信息隔离（回填后口径）

- 竞价字段（`gap_pct`、`auction_amount`、`volume_ratio`、`turnover_rate` 等）可用于
  **9:29 之后、9:30 买入决策**（`eligible_pre_open=true`）；
- 仍禁止：以 9:25 集合竞价价直接作为成交价（必须从 9:30 连续竞价模拟成交，回补设计
  §7 / 研究层 §4 纪律不变）；
- 回测中 `available_at=09:29` 保证“决策时点 ≥ 可得时点”，无未来穿越；极端延迟场景
  由前向模拟人工记录校准，不改变回测口径；
- 竞价字段不用于盘中动态决策（`eligible_intraday=false`）：它们描述 9:25 快照，不随
  盘中更新。

## 8. 验收与门禁

1. 离线测试：5 个新资产工具（计划/备份/发布/验收/回滚）测试全绿；全量离线测试
   回归通过；
2. 隔离测试库演练：发布 → 独立验收 → 回滚 → 恢复 `unknown`/`NULL` 全部通过；
3. 生产发布前门禁：工作树干净、计划绑定提交与脚本哈希、目标区间当前全 `unknown`、
   备份完整（行数与 `source_row_hash` 一致）、生产 dry-run 通过并已回滚；
4. 正式发布仅允许 `--apply --confirm-target stock_db --confirm-rows 2908410`；
5. 发布后独立只读验收：`raw=2908410`、`unknown=0`、`documented=2908410`、
   `available_at=09:29:00+08` 全行一致、数值列与 `source_row_hash` 与备份逐行一致、
   运行台账 1 条；
6. 回滚按 `run_id` 精确执行并复验 `unknown=2908410`，属破坏性操作，仅异常时单独授权。

## 9. 拍板记录（2026-08-10，按建议全部 A）

| 编号 | 决策点 | 拍板结论 | 影响 |
|---|---|---|---|
| D6-1 | `available_at` 取值 | A：09:29:00+08（窗口保守末端） | 09:26 更早但夸大可得性；09:29 对 9:30 决策仍充分且 PIT 更安全 |
| D6-2 | `availability_quality` 取值 | A：`documented`（规则依据） | 与未来 `observed`（实测）行区分，不混淆两类证据 |
| D6-3 | 研究层 `pit_safe_historical_claim` 与 `observed_forward_required_for_pit_claim` | A：`pit_safe_historical_claim=true` + audit 注明“documented 规则依据”；`observed_forward_required_for_pit_claim=false`（前向模拟人工记录转为纪律校准，不作 schema 阻断） | 保持两类声明可区分；杜绝两个布尔字段语义矛盾 |
| D6-4 | 与 v1.1 特征集版本关系 | A：分离，本版本只做能力解锁与标志翻转 | 单变量纪律：特征集变更另开版本 |

## 10. 下一步

1. ✅ D6-1–D6-4 已拍板（2026-08-10，按建议全部 A），已登记本文与
   CHANGELOG/PROJECT_STATUS/DEVELOPMENT_STANDARD/TECHNICAL_INDEX；
2. ✅ 隔离测试库演练已收口（2026-08-10/11，第 3 轮，`run_id`
   `58019d5c-5701-4a07-aed5-e27a34e4da33`，验收 10/10 + 聚合通过，回滚后恢复
   `unknown/NULL`；执行记录见 `docs/STK_AUCTION_AVAILABILITY_RUNBOOK.md` §8）；
3. ✅ 生产 dry-run 与正式发布已完成（2026-08-11，`run_id`
   `fa3d940e-67a6-47c2-8d55-22832095649c`，独立验收 psql 10/10 + 聚合通过、验收器
   逐行一致）；生产回滚仅按正式回执单独授权；
4. 重跑研究层 dry-run（新冻结提交）→ 独立验收 → 输出 `pre_open` 竞价资产；
5. 开 v1.1 特征集版本（竞价强度/高开过滤 + 概念缺失惩罚）→ 交集窗口 walk-forward
   对比报告（vs v1、vs −9.593% 锚点）→ 通过后再冻结前向模拟配置。
