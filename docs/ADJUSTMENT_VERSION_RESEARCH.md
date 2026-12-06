# 整段复权版本研究

接续 `docs/ADJUSTMENT_OVERLAY_RESEARCH.md`。上一轮只补 NULL 方案因 8 个股票的
非空重叠冲突而正确阻断；本轮另立完整替代研究情景，旧快照和旧实验均保留。

实现：`scripts/capture_adjustment_version.py`、`scripts/research_adjustment_version.py`、
`scripts/research_response_evidence.py`；协议 `schemas/research_adjustment_version_v1.json`。
独立原函数验收 `scripts/verify_adjustment_version_parity.py`。

规范目录：`reports/adjustment_version_20261029`。结果与后续计划分别为目录内
`REPORT.md`、`validation.json`、`NEXT_STEP.md`；以实际验收状态为准。

固定 43 个信号日、2601 个 U 窗口，逐窗取截至 T 最后61条真实观测（短窗全部保留），
并集为 87286 键、1312 股票、136 日期；38996 个旧 NULL、48290 个旧非空。
本轮重新采集全部日期，另复查三个预先选定日期，834 查询、每查询2次累计上限、总预算2000次。
每个 HTTP 响应先留脱敏正文、原始/存储摘要、状态和时间，传输失败保留安全类型收据。
恢复计入 started，成功请求不重发，硬失败不自动重试，禁用自动重定向。

所有研究面板因子均来自当前这轮采集，不回退旧值、填1、缩放或改变未复权 close。
重复/错日/非正因子、缺键及收尾冲突均阻断；固定6页形状不构成全市场完整性声明。
三个日期的有限重查也不能证明供应商提供了单一原子快照。

并列计算旧填1、严格旧库存与当前供应商研究版本的位置观察，区分可计算性、数值变化和标签转移。
16个短窗口保持真实历史长度；本轮不会将面板覆盖或数学对拍当成历史可用性、策略或收益认证。

新实验运行：

```bash
venv/bin/python -B scripts/capture_adjustment_version.py prepare --output reports/version_NEW/frozen
venv/bin/python -B scripts/capture_adjustment_version.py capture --bundle reports/version_NEW/frozen --output reports/version_NEW/capture
venv/bin/python -B scripts/capture_adjustment_version.py replay --bundle reports/version_NEW/frozen --capture reports/version_NEW/capture --output reports/version_NEW/replay
venv/bin/python -B scripts/verify_adjustment_version_parity.py --experiment reports/version_NEW
```

输出必须新建；只有未封存、没有硬失败且未耗尽累计预算的采集可 `--resume`。
修改研究代码需另起冻结协议，不能沿用旧实验继续写入。
