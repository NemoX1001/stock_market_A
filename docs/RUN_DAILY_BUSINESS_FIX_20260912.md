# run_daily 业务修复与上线说明

## 范围

统一官方涨跌停价格比较（浮点容差 0.000001 元）；缺限价不猜涨停。
交易日严格按 Tushare 日历解析，库内缺少相邻日则停止；缺失行情只有存在
Tushare suspend_d 全天停牌证据时才允许延续连板。停牌续板代码列在深度修复
输出的 resumed_streaks 中，不能与普通连续交易日涨停混同。

daily_log 新增 auto_* 计数及 *_source 来源：未成熟计数为空，自动值可重算，
人工值保留。信号重跑保留日志扩展字段。旧记录没有来源，无法可靠区分人工与
自动，因此按人工覆盖保守保留；历史零值修正另行审阅，不擅自迁移。

三线 trades 新增 auto_filled、filled_source、auto_fill_reason、auto_notes。
直接修改 filled 为不同于 auto_filled 的值会在下次回填识别为人工确认。
若人工值恰好等于自动值，应显式填写 filled_source=manual。
人工确认后重新计算冻结 gross_return/net_return；原冻结公式与20bp假设不变。
actual_entry_price、actual_exit_price、actual_fees 为人工输入；actual_fees 是
总费用占买入金额的比例（0.001 表示10bp）。只有人工确认成交及实际价格齐全
才计算 actual_gross_return；实际费用齐全才计算 actual_net_return。
实际收益不使用冻结假设费用，不把研究退出日期视为真实退出证明。
A线条件退出仍为原有独立研究对照序列，不是实际成交收益。

Excel与AI跌停均比较 down_limit。梯队中原“量比”改名“较前日成交额倍数”，
无开板证据不标“回封”；未知开板次数、最后封板时间留空。BaoStock五分钟
触板时刻是区间终点估计，报表标“触板时间(约)”。

四源计划/备份匹配使用实际数据库名，逐源隔离异常；Git留痕失败不阻断核心
任务，--skip-four-sources 时不执行自动留痕。

## 运行

原入口不变：venv/bin/python run_daily.py [YYYYMMDD]。
新增 --plan 仅打印执行计划，不入库、不提交Git；显式日期时无需连接数据库。
run_daily 拒绝早于库内最新日的单日覆盖，避免破坏后续连板。
历史修正使用 deep_fix_streak.py START --rebuild-through LATEST，必须覆盖最新日，
整段单事务，失败全部回滚。先在隔离库预览；--preview 仅支持隔离SQLite。
不要将历史重算命令直接加入定时任务。

日历或停牌服务不可用时会明确失败，不再用工作日或库内相邻日期猜测。
恢复服务/补齐缺口后可重跑。--database 延续原语义：四源与回填目标，核心
入库仍使用 STOCK_DB_URL；不要把该参数当作完整流水线隔离开关。

## 验证证据

项目 reports/run_daily_fix_20260912/ 保存回归日志、test_summary.json、
授权的40日隔离快照 replay.sqlite、官方 calendar.json、30日回放结果。
回放范围20260803—20260911，共166272条日行情；独立整数分单位算法核对
连板与修复结果一致。共116条差异（6条一分钱容差误判、110条连板向后修正），
重复运行零差异，Excel/AI跌停数量逐日一致。未修改生产历史数据。

完整编排以模拟子任务验证成功、核心失败、可选失败和重跑；不将该验证等同
于生产数据源端到端运行。实际网络日历已读取；正式完整流水线待正常收盘运行。

## 回退

上线前记录 Git 基线及修改文件哈希，保存原文件归档和发布清单至
reports/run_daily_fix_20260912/release/。回退时先确认无流水线运行，再按清单
恢复原文件（新增文件单独处理），不改动数据库和运行记录。若期间存在新修改，
先核对差异，不直接覆盖。上线结果和提交号见同目录发布清单。
