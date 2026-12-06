# 历史身份接入隔离重算

历史日信号不能直接使用当前 stock_basic.name 判断当时是否带 ST 标记。本研究入口按名称历史的生效区间和公告日期匹配，再与当日事件名称对照。名称证据不等同于交易所风险警示状态的法律认证，也不证明历史数据当时已实时可得。

- 仅允许独立 stock_research_* 数据库，且拒绝环境配置中的生产数据库。
- 研究库采用 repeatable read / read only 事务，保存事务快照标识。
- 基础组装函数新增可选 identity_map；现有每日生产调用不传该参数，默认行为保持不变。
- 明确提供身份输入时，未知或冲突候选增加 historical_identity_unknown / historical_identity_conflict，并在选股和 A1 当日合格池中位数计算前排除。
- 已匹配名称作为信号展示名称，历史 ST 保留原 st_excluded 排除原因。未匹配时不使用当前名称补空。
- 比较名称时规范化全角字符、空格和大小写；真实名称差异仍记为冲突。
- 仅支持完整事件口径；替代口径预览与身份研究不能静默混用。

数据接口：Tushare namechange（https://tushare.pro/document/2?doc_id=100）。按单只股票取得完整历史，不能把查询参数中的公告日期范围误当成名称生效范围。匹配使用返回记录的 start_date / end_date（含边界），要求 ann_date 不晚于信号日；缺失、重叠、异常区间或公告时间未知均保留未知。

命令示例（在项目根目录）：

```bash
venv/bin/python scripts/historical_identity_replay.py \
  --database stock_research_20261021_1008_1009 \
  --baseline reports/history_rebuild_20261021/recomputed_1008_1009 \
  --history reports/history_rebuild_20261021/identity_replay_20261022/name_history.json \
  --output reports/history_rebuild_20261021/identity_replay_20261022/NEW_OUTPUT
```

输出目录必须是新目录。完整候选池确定采集范围，不能根据后续收益选择样本。输出保留名称快照、原信号副本、哈希、逐字段差异、身份判定及严格历史接入结果。生成路径复用现有数据库重算函数；文件验证覆盖保存后的行哈希与因子语义，不称为第二套完全独立策略实现。

历史身份通过不能消除事件 source_gap；存在任一原有严格检查失败仍阻止收益比较。未计算收益、未写正式账本、未覆盖正式历史信号。
