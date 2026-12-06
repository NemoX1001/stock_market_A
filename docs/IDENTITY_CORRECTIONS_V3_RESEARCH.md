# 研究身份纠错层 v3

本层是独立、回顾性的人工证据覆盖层，不是生产发布、未见样本验证或逐日证券状态认证。它继承旧 v2 的名称比较，只为事先审阅的七个股票日处理名称冲突。旧 v1/v2、事件归一化、三条策略与发布门禁均未被改写。

## 适用范围

| 日期 | 证券 | 原始差异 | 研究版处理 |
| --- | --- | --- | --- |
| 20260827 | 301666.SZ | 大普微 / 大普微-UW | 精确名称别名 |
| 20260827 | 688790.SH | 昂瑞微 / 昂瑞微-UW | 精确名称别名 |
| 20260907 | 603030.SH | 历史源云阙智算 / 两事件源全筑股份 | 仅当天更正历史比较名 |
| 20260908 | 603083.SH | 剑桥科技 / XD剑桥科 | 精确除息日及实施分红记录约束 |
| 20260922 | 688781.SH | 视涯科技 / 视涯科技-UW | 精确名称别名 |
| 20261019 | 301666.SZ | 大普微 / 大普微-UW | 精确名称别名 |
| 20261022 | 603373.SH | 安邦护卫 / XD安邦护 | 精确除息日及实施分红记录约束 |

没有通用删除 U/W、XD、XR、DR、N、ST 的代码，也没有模糊匹配简称。代码、市场、日期、两个供应商的原名及完整单股历史指纹都必须匹配冻结台账。历史区间缺失/重叠、公告日期未知/晚于信号日、分红未实施或证据不符时，不允许纠错通过。已有 v2 一致结果直接保留，不额外更正。

全筑股份的更正只覆盖 20260907。上一步已核阅提议更名未通过的股东会公告；本步补核[发行人 2026 半年度报告全文转载](https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=12535607&stockid=603030)，20260826 公告的封面与股票简况确认代码 603030、简称全筑股份，释义将云阙智算列为子公司。结合该日两个事件源，支持有限单日研究更正，不能据此无限延长旧名称区间。转载性质和人工推断已记录在独立 supplement 中。

## 实现与证据

- 契约：`schemas/research_identity_corrections_v3.json`。
- 纯名称层：`scripts/research_identity_corrections_v3.py`。
- 离线冻结/重放：`scripts/replay_identity_corrections_v3.py`。
- 单日正面证据补记：`docs/research_identity_v3_primary_supplement.json`。
- 回归测试：`tests/test_research_identity_corrections_v3.py`。

旧的 `reports/expanded_cases_20261023/primary_evidence.json` 与 138 个 API 响应保持不动。新台账保存原历史全行、原供应商名称、旧 v2 结果、适用日、证据引用与哈希；U/W 作为观察到的治理/风险标识保留，不认证每日 U/W 状态。ST 名称与逐日 ST 清单仍由原门禁交叉核验。

外部公告全文尚未本地归档。台账哈希保护的是已核阅笔记、API 证据和实现版本，不是对外部网页的独立真实性认证。所有历史可用性仍为 unverified，不得据此声称 PIT 安全。

## 离线复验

在项目根目录依次运行，输出目录必须是新的，禁止覆盖既有产物：

```bash
venv/bin/python scripts/replay_identity_corrections_v3.py prepare \
  --output reports/identity_v3_NEW/frozen
venv/bin/python scripts/replay_identity_corrections_v3.py replay \
  --bundle reports/identity_v3_NEW/frozen --output reports/identity_v3_NEW/replay
venv/bin/python scripts/replay_identity_corrections_v3.py replay \
  --bundle reports/identity_v3_NEW/frozen --output reports/identity_v3_NEW/offline_recheck
```

先生成带校验和的计划与台账，再进行完整 4315 事件/44 依赖日/43 信号日身份重放。重放先严格重建 v2 原结果，确认仅台账七条发生变化，检查 ST 排除集不变，并测试倒序、固定种子洗牌。任何原输入或已冻结实现变动都会拒绝复验；修改实现须另建新冻结目录，不得重算旧校验和冒称原版本。

当前验收产物：`reports/identity_corrections_v3_20261023`。v3 研究范围计数为 4129 条非 ST 纳入、181 条 ST 排除、5 条事件阻塞；v2 仍为 4122/181/12。剩余三条分类冲突、两条缺源不被名称层豁免。两个题材目录、四组来源链与后续完整因子快照任务仍独立存在。

下一项为独立事件模型版本设计：分开收盘状态、盘中路径和原始来源断言，事先冻结口径，再测全窗口下游计数影响。不得直接删去冲突标签、补造缺失源或按收益选择解释。本层不运行策略、执行模拟或收益计算，也不接入生产报告。
