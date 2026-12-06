# 两个题材目录的查询覆盖研究

本阶段接续晋级率队列研究，目标固定为 20260817、20260824，不改生产数据、策略或历史门禁。
旧候选分别只有 2594 行/39 个题材、2464 行/48 个题材；旧的短页终止只说明一次查询返回不足
3000 行，不能独立认证整个题材目录。

先冻结规则、实现、44 个依赖日的题材代码观察集合、原库两个目标分区和旧候选，再访问接口。
日期/数据库分配沿用原窗口：20261008/09 使用既有研究库，其余用 stock_db，均为只读可重复读事务。
查询集合是固定窗口中观察过的代码，不冒称全市场题材目录，也不证明这些代码在每个历史日均存在。

查询形状事前固定：两天分别按 3000 行取 4 页、按 1000 行取 16 页（短页不提前停止），
逐个观察代码按目标日期查询，最后重复两次日期首屏。前后首屏有助于识别捕获期间变化，
但不是同一时点原子快照。共同键全部业务字段精确对账；分页重叠、字段冲突、旧键消失、
忽略过滤器、命中单题材上限或请求失败均保留为阻塞，不能择优拼数据制造通过。

官方依据：[Tushare 题材成分文档](https://tushare.pro/document/2?doc_id=351)，说明单次最多
3000 条及按代码、日期查询。本研究的两种 offset 查询是对现有采集方式的显式实测，不把
未在参数表列出的分页行为当作官方完整性保证。文档 350 当前返回 404；本次没有取得独立
全市场题材目录的认证来源。

请求总预算 2000，单查询包括续取最多两次，每次 20 秒超时，查询间隔至少 0.65 秒。
发出请求前持久化计数；中断的请求也占预算。只有 HTTP 200、业务 code=0 和有效数据结构
才能接受空响应。收据和响应文件留哈希，不保存 Token、请求鉴权体或错误消息。

运行顺序（所有输出目录必须新建，不能覆盖既有实验）：

```bash
venv/bin/python scripts/capture_catalog_coverage.py prepare --output reports/catalog_NEW/frozen
venv/bin/python scripts/capture_catalog_coverage.py capture --bundle reports/catalog_NEW/frozen --output reports/catalog_NEW/capture
venv/bin/python scripts/capture_catalog_coverage.py replay --bundle reports/catalog_NEW/frozen --capture reports/catalog_NEW/capture --output reports/catalog_NEW/replay
venv/bin/python scripts/capture_catalog_coverage.py replay --bundle reports/catalog_NEW/frozen --capture reports/catalog_NEW/capture --output reports/catalog_NEW/offline_recheck
```

未完成的 capture 可用原 bundle、原 output 和 `--resume` 续取；不清零请求或单查询次数。
完整捕获被封存后不能继续改写。replay 不访问数据库/API；原始响应、查询形状和业务结论均可离线复查。
历史可用性始终是 unverified reconstruction，不生成信号或收益，不自动发布候选。

## 2026-10-27 验收

规范产物：`reports/catalog_coverage_20261027_v2`。251 个观察代码、544 个固定查询全部成功，
两日的四种查询形状分别精确返回 2594 行/39 题材、2464 行/48 题材，与旧候选全部业务字段一致。
两次离线重放三份业务文件哈希相同，28 项相关测试通过。原库目标业务行在捕获前后未变。

没有发现可继续补出的成员，但也没有取得独立全市场目录认证。8 月 24 日原库 418 行/4 题材
与候选的 2046 行/44 题材差额仍未发布。此次完成查询覆盖复核，不升级完整性或历史门禁。
下一步按规范产物内 `NEXT_FACTOR_INPUTS.md` 冻结完整因子原始依赖，保留所有未认证标记，
不缩窗、不删缺口日、不先计算收益。供应商问题草稿已准备在本地，没有发送。
