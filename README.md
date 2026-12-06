# A股游资量化复盘系统

这是一个以 PostgreSQL 为数据中枢、Tushare Pro 为主要数据源的 A 股日频复盘系统。系统在收盘后更新行情、资金、龙虎榜、估值和财务数据，计算连板高度，生成 Excel 复盘报告和 AI 分析提示词。

## 快速开始

```bash
cd /home/xin_1001/workspace/stock_data
source venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
# 编辑 .env，填写 TUSHARE_TOKEN 和 STOCK_DB_URL
python run_daily.py
```

指定交易日重跑：

```bash
python run_daily.py 20260728
```

每日入口先核对四源分区并阻止同库同日的并发运行。退出码 0 表示完整成功，
2 表示四源缺口或可选步骤降级/失败（核心数据仍可能完成），1 表示入口或
核心步骤失败；仅 kpl_list 缺席时仍允许生成明确标记的预览预案。

手工运行默认不会创建 Git 提交。只有明确接受自动提交六个运行记录 CSV 时才使用：

```bash
python run_daily.py --auto-commit-running-records
```

运行离线测试：

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

历史区间回溯：

```bash
python run_backfill.py 20260701 20260728
```

## 文档导航

- [Codex CLI 仓库规则](AGENTS.md)：接手顺序、安全边界、验证与交付纪律
- [当前任务台账](TASKS.md)：现行任务、阻断条件和待决策事项
- [项目资料地图](docs/PROJECT_MAP.md)：代码、文档、规范、证据与运行资产导航
- [Codex CLI 交接说明](docs/CODEX_CLI_HANDOFF.md)：当前分支、工作树快照和建议首个任务
- [系统架构](docs/ARCHITECTURE.md)：组件、数据流和脚本职责
- [每日流水线](docs/PIPELINE.md)：执行顺序、输入输出和失败策略
- [数据字典](docs/DATA_DICTIONARY.md)：字段、单位、主键及业务口径
- [运行手册](docs/OPERATIONS.md)：配置、日常运行、回溯和恢复
- [可靠性与质量门禁](docs/RELIABILITY.md)：事务、幂等、数据校验和已知边界
- [开发规范](docs/DEVELOPMENT_STANDARD.md)：状态记录、开发流程、数据契约与模型替换基础
- [策略可成交回测](docs/STRATEGY_EXECUTION_BACKTEST.md)：T+1、可买性、成本和小资金 Top-N 口径
- [首轮可成交基线](docs/STRATEGY_EXECUTION_BASELINE_20260729.md)：131 日结果、淘汰项与下一轮研究方向
- [逆势首板研究协议](docs/YOUZHI_FIRST_BOARD_RESEARCH_PROTOCOL.md)：账户边界、特征契约、冻结流程和模拟盘门禁
- [涨停事件数据采集设计](docs/LIMIT_EVENT_DATA_ACQUISITION_DESIGN.md)：四源权限、历史边界、数据分层和授权阶段
- [涨停事件迁移手册](docs/LIMIT_EVENT_SCHEMA_MIGRATION_RUNBOOK.md)：阶段 B 备份、迁移、验收和回滚
- [`kpl_list` 回补手册](docs/KPL_LIST_BACKFILL_RUNBOOK.md)：阶段 C 只读下载、续跑和验收
- [规范化 v1 口径决策备忘](docs/LIMIT_EVENT_NORMALIZED_V1_DECISIONS.md)：UNRESOLVED、ST 单边等决策点
- [`kpl_concept_cons` 回补设计](docs/KPL_CONCEPT_CONS_BACKFILL_DESIGN.md)：题材成分回补工具规格
- [`kpl_concept_cons` 发布手册](docs/KPL_CONCEPT_CONS_PUBLICATION_RUNBOOK.md)：题材成分发布、验收与回滚步骤
- [`stk_auction` 回补设计](docs/STK_AUCTION_BACKFILL_DESIGN.md)：盘前集合竞价回补工具规格
- [策略路线图](docs/STRATEGY_ROADMAP.md)：到真实资金前的目标、里程碑与判据（评审版，2026-08-14）
- [逆势首板研究协议](docs/YOUZHI_FIRST_BOARD_RESEARCH_PROTOCOL.md)：账户边界、特征契约、冻结流程与模拟盘门禁
- [首板评分 v1 设计](docs/FIRST_BOARD_SCORING_V1_DESIGN.md)：候选池、特征-决策时点矩阵、评分骨架、交易纪律与版本迭代纪律
- [board_ladder v2 设计](docs/BOARD_LADDER_V2_DESIGN.md)：连板梯队候选层（三层 ≤4 板 + 题材联合维度）
- [board_ladder v2 证据](docs/BOARD_LADDER_V2_EVIDENCE.md)：v2 候选层 dry-run 与独立验收
- [walk-forward 报告设计](docs/WALK_FORWARD_V1_REPORT_DESIGN.md)：已见样本回测、撮合/熔断/空仓/双槽与门禁口径
- [特征诊断证据 v1.4](docs/FEATURE_DIAGNOSIS_V1_4_EVIDENCE.md)：A 级 = 0 → 回策略前提审查
- [技术资产索引](docs/TECHNICAL_INDEX.md)：项目继承入口和资产状态
- [数据库参考 DDL](sql/schema.sql)：新环境建表参考

## 目录结构

```text
stock_data/
├── run_daily.py                 # 每日统一入口
├── run_backfill.py              # 历史交易日回溯入口
├── entry_point.sh               # 可选定时入口
├── scripts/
│   ├── runtime.py               # 配置、日期、数据库原子写入
│   ├── update_today_all.py      # 行情/资金/龙虎榜/指数
│   ├── deep_fix_streak.py       # 连板高度
│   ├── fetch_limit_details.py   # 封板时间与量比
│   ├── update_valuation.py      # 每日估值
│   ├── update_fina.py           # 财务指标
│   ├── export_report.py         # Excel 报告与策略落库
│   ├── backtest_strategy_execution.py # 版本化策略只读可成交回测
│   ├── probe_limit_event_sources.py # 涨停事件四源只读探针
│   ├── backfill_kpl_list_dry_run.py # kpl_list 历史可续跑 dry-run
│   └── generate_ai_prompt.py    # AI Prompt
├── reports/                     # 产出目录
├── docs/                        # 项目文档
├── sql/                         # 数据库参考 DDL
└── tests/                       # 离线测试
```

## 安全说明

真实 Token 和数据库密码只能放在 `.env` 或进程环境变量中。`.env` 已加入 `.gitignore`。如果密钥曾经写入源码或发送到外部系统，应立即轮换。
