# Project implementation record: 2026-10-09

Scope: runtime reliability, explicit research status, and execution-model correctness.

The legacy three-line results assume a signal-day limit-price entry despite end-of-day inputs. Complete sources and passing workbook checks do not certify executable returns.

Confirmed execution defect: changing only a future intraday low changes Top-N selection, because the engine filters future evaluability before ranking. Rank must be fixed before execution outcomes; unfilled slots remain cash.

Prior exploratory results are not certified: forward A1 included an extra L1 filter, historical A1 did not; temporary equity curves omitted overlapping capital and sometimes the initial equity peak. BC1 lacks a complete executable historical retest.

Remaining research gates: confirmed exchange calendar, delayed exits and suspensions, daily marked portfolio equity, input snapshots and hashes, historical sample adapters for M6/A1/BC1, and untouched forward validation.

## 第一批落地（2026-10-09）

- 财务增量改用跨股票公告查询 `fina_indicator_vip`，已用20261008的一条只读请求确认当前账号可用。普通接口全量路径改为逐股调用。调度器传入目标公告日，避免补历史时查询当天公告。
- 增量分页设置100次上限，验证返回公告日，重复页面或权限失败直接失败，不发布部分分页结果，不静默扫描全市场。
- 恢复任务新增独立日志并关联原运行，记录产物 stale / rebuilding / validated / unverified 状态；不篡改旧失败记录。步骤开始即落盘，记录PID。强制杀进程后的自动存活判定仍待实现，PID字段本身不保证进程身份。
- 三线术语块增加执行研究警示，影响下次生成的Excel和速览卡；已有报告未批量重写。
- Top N在信号日字段上排序，不因未来无法成交或缺退出行情补选。开盘触及涨停按保守不可成交处理，不再用当日最低价判断开盘买得到。未知退出使组合指标不可用；确定未买入的名额保留现金。
- 回测日期映射使用确认交易日历；缺失行情不会跳到下一条库内日期。

当前引擎仍标记 research_only：延期卖出、持仓逐日估值、完整数据版本证据和三线适配尚未完成。本批修复不能用于宣称策略已通过实盘认证。

验证：恢复/运行记录7项、执行回测11项、优化与财务9项、三线术语5项、日调度15项，共47项定向测试通过；git diff --check通过。完整测试集因既有大型历史样本反复读取而主动停止，未宣称全量通过。财务接口仅做一条只读能力检查，未运行生产回填。正式台账未由本批修改，未提交Git。

## 当晚继续执行

- 经用户授权，第一批代码提交为 `1587431`；已有运行台账另存为 `cb9a200`，均未推送。上段“未提交”描述的是第一批交付时的状态。
- 10月9日四源重新执行：limit_list_d 91行、kpl_concept_cons 13478行、stk_auction 6089行均经备份后发布。kpl_list两次请求仍五类全空，未伪造正常空分区。恢复日志保留partial，后续报告只能标注为缺源预览。
- 新增独立 `portfolio_execution.py` 研究模块：预先冻结排名，D+1开盘尝试买入、D+2起收盘尝试卖出；涨停开盘不成交，停牌/跌停退出延期；固定资金槽、整手、双边费用、逐日估值及包含初始净值的回撤。当天收盘资金不会用于当天开盘。
- 缺行情或停牌状态未知时整段收益标记不可用；停牌明确时沿用最后估值；复权因子变化拒绝计算，等待公司行动现金/股数权益模型，不冒充已经处理分红送转。期末未退出保留持仓，不强制平仓。
- 三线统一接口使用三份独立初始资金，不代表三策略合并账户。只接收信号时已冻结排名的订单，尚未接入生产历史信号，也不读取旧trades收益作为真实成交。
- 本模块仍为研究模拟：不证明开盘/收盘真实可成交、未模拟盘口流动性或冲击；整手及费用是参数化假设，不能称为所有板块的完整交易规则。历史适配、数据快照与样本外检验仍待完成。
- 新模块15项加原47项，共62项定向回归通过。今日只读数据库核对：daily_price 5559、stock_moneyflow 5573、daily_basic 5559、index_daily 5；raw_kpl_list仍为0，不能宣称完整补齐。
