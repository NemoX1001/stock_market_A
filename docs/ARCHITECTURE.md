# 系统架构

## 1. 架构目标

系统围绕四个原则设计：同一交易日口径、数据完整后再落库、同一日期可安全重跑、报表能够追溯到明确的数据表和计算逻辑。

## 2. 逻辑架构

```mermaid
flowchart TD
    A[run_daily.py] --> B[update_today_all.py]
    B --> P[(daily_price)]
    B --> M[(stock_moneyflow)]
    B --> T[(top_list / top_list_detail)]
    B --> I[(index_daily)]
    P --> C[deep_fix_streak.py]
    C --> P
    P --> D[fetch_limit_details.py]
    D --> L[(limit_details)]
    A --> V[update_valuation.py]
    V --> DB[(daily_basic)]
    A --> F[update_fina.py]
    F --> FI[(fina_indicator)]
    P --> R[export_report.py]
    M --> R
    T --> R
    L --> R
    DB --> R
    FI --> R
    R --> S[(strategy_picks)]
    R --> X[Excel 报告]
    S --> G[generate_ai_prompt.py]
    G --> Y[AI Prompt]
```

涨停事件研究采用与正式日报隔离的旁路架构。阶段 B 空结构已部署，尚未回补或接入日报：

```mermaid
flowchart LR
    P[只读 source probe] --> TS[Tushare 四接口]
    TS --> V[字段/分页/单位门禁]
    V -. 阶段 C 才允许写入 .-> R[(四张 raw 表)]
    V --> J[(limit_event_ingest_runs)]
    V --> Q[(limit_event_partitions)]
    R -. 后续派生 .-> E[(统一事件/题材/竞价事实)]
    E -. 独立研究 .-> S[逆势首板评分与前向模拟]
    R -. 不覆盖 .-> P0[(daily_price / limit_details)]
```

## 3. 分层

### 编排层

- `run_daily.py`：串行执行日常任务，核心任务失败立即停止。
- `run_backfill.py`：通过交易日历枚举历史日期，复用唯一的每日入口。
- `entry_point.sh`：可选的 cron/计划任务入口，不承载业务逻辑。

### 运行时基础层

`scripts/runtime.py` 统一负责：

- 从环境变量或根目录 `.env` 读取配置；
- 校验 `YYYYMMDD` 日期；
- 通过 Tushare 交易日历解析最近已收盘交易日；
- 查询数据库最近交易日；
- 在单个数据库事务中替换某张表的一个交易日分区。

### 数据采集与派生层

- 原始/准原始数据：`daily_price`、`daily_basic`、`stock_moneyflow`、`top_list`、`top_list_detail`、`index_daily`、`fina_indicator`。
- 业务派生数据：`daily_price.limit_times`、`limit_details`、`strategy_picks`。
- 维度与映射：`stock_basic`、`tdx_concepts`。
- 隔离研究原始层：`raw_kpl_list` 和 `raw_limit_list_d` 已发布历史数据；
  `raw_kpl_concept_cons`、`raw_stk_auction` 仍为空。运行与分区溯源分别进入
  `limit_event_ingest_runs`、`limit_event_partitions`。
- 隔离规范化研究层：`limit_event_normalized` v1 当前仅由只读脚本生成本地哈希资产，不在
  数据库建表，也不接入正式策略或日报。

### 展示层

- Excel 报告存放在 `reports/复盘_YYYYMMDD_专业版.xlsx`。
- AI Prompt 存放在 `reports/AI_Prompt_YYYYMMDD.txt`。

## 4. 关键依赖方向

`daily_price` 是事实源。`limit_times` 必须先计算，`limit_details` 才能筛出涨停股票；报表必须在行情、连板、估值均成功后运行。禁止报表脚本反向修改行情事实表。

## 5. 历史脚本边界

`archive/`、`scripts/archive/` 和根目录的旧版临时脚本不属于生产调用链。它们只能用于参考，不应由定时任务或新代码导入。所有新增功能应接入 `run_daily.py` 或 `run_backfill.py`。

涨停事件研究是这一规则的临时例外：在完成历史回补、数据验收和前向验证之前，它保持
独立入口，不接入 `run_daily.py` 或 `run_backfill.py`。是否升级为正式生产依赖必须另作
决策并更新架构、流水线和可靠性文档。
