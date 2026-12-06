# 停复牌执行状态与估值适配

代码：scripts/market_execution_inputs.py、scripts/build_execution_market_snapshot.py、scripts/portfolio_execution.py。适用于冻结信号之后的日线研究执行，不接触生产账本。

## 数据契约与政策

停复牌字段依据 [Tushare suspend_d](https://tushare.pro/document/2?doc_id=214)；开盘成交证据依据 [Tushare stk_auction](https://tushare.pro/document/2?doc_id=369)。

| 证据 | 开盘处理 | 收盘处理与估值 |
|---|---|---|
| 完整停复牌响应、正常日线、无停牌事件 | 日线开盘模型 | 日线收盘模型 |
| S 且时段为空、无有效日线 | 全日停牌，取消新买入 | 持仓延后退出；有当日复权因子且未变时沿用上一已观察收盘，并记录来源日期 |
| 日内 S，明确时间区间 | 研究规则按 09:30 检查，覆盖该点则放弃开盘交易 | 覆盖 15:00 或恰好在该时点结束均保守地延后退出；有有效日线时仍可按日线收盘盯市 |
| R 且时段为空、有日线 | 单靠该记录保持未知；有已验证开盘竞价成交证据才确认开盘状态 | 使用日线收盘研究模型 |
| 混合事件、未知时段、响应失败/达到 5000 行上限、错日 | 保留未知 | 所需状态不明时阻止收益计算 |

这些规则不证明真实集合竞价排队成交。日内 09:30 检查是保守的日线模型约定，不等于证明可在 09:25 集合竞价成交。复牌当日收盘使用日线研究模型；如有混合或无法解释的日内事件，仍保留未知。

## 复牌开盘证据

仅提供正成交量还不够。额外证据必须来自 stk_auction，且外部采集步骤已经复验原始行哈希；代码检查日期/股票唯一、哈希格式、正价格/成交量/金额、竞价价与日线开盘价一致（半分内）、量额一致（允许少量精度误差）。有冲突仍未知。

此证据用于事后验证执行时点，不用于 T 日信号或排名；未成交不提升后一名。确认开盘状态后仍执行涨停开盘不可买、一手股数、独立资金槽位和费用等原规则。

## 停牌估值与复权

- 停牌日的 open/close 不填造为前收盘，适配器保存 valuation_reference 和 valuation_mode 供审计。
- 执行器沿用该持仓最后一次已观察收盘，equity.carried_marks 保留 symbol、price、as_of；这属于账面估值而非停牌期间的市场可成交价。
- 必须取得当日的复权因子，不能用上一日因子向前填充。复权因子缺失、类型异常、来源冲突或较持仓成本期变化时，收益计算保持 incomplete。
- 现金股利、送转与配股权益模型尚未实现，因此不能通过改价格或持仓数量掩盖复权变化。
- 到期遇停牌或收盘不可交易时逐日延后；期末仍持有则保留未平仓，不强制卖出。

旧的研究 bars 若只有显式 suspended 布尔值，继续遵循原规则；新 bars 可增加 open_tradable / close_tradable。显式给出未知时不会退回默认可交易状态。

## 构建与验证

```bash
venv/bin/python scripts/build_execution_market_snapshot.py \
  --market reports/history_rebuild_20261021/market_inputs/market_snapshot.json \
  --suspension reports/history_rebuild_20261021/market_inputs/suspension_responses.json \
  --factors reports/history_rebuild_20261021/execution_evidence_20261022/factors.json \
  --references reports/history_rebuild_20261021/execution_evidence_20261022/references.json \
  --auctions reports/history_rebuild_20261021/opening_auction_evidence_20261022/auctions.json \
  --output-dir reports/NEW_EXECUTION_MARKET
```

输出必须使用新目录；输入副本、输入/代码 SHA256、状态覆盖、问题和来源保留在目录内。缺少 --auctions 时不会猜测复牌开盘权限。

验证覆盖 tests/test_market_execution_inputs.py、tests/test_portfolio_execution.py、tests/test_three_line_history.py。数据适配通过不代表信号质量门通过；source_gap 等严格检查仍先于策略收益模拟。
