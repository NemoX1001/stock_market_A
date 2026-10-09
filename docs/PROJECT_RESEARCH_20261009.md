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
