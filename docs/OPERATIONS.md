# 运行手册

## 首次配置

```bash
cd /home/xin_1001/workspace/stock_data
cp .env.example .env
chmod 600 .env
```

编辑 `.env`：

```dotenv
TUSHARE_TOKEN=你的真实Token
STOCK_DB_URL=postgresql+psycopg2://用户名:密码@localhost:5432/stock_db
```

如果 Token 或密码曾硬编码在源码中，应在迁移后立即轮换。

## 每日手动运行

建议在交易日 16:00 后运行：

```bash
source venv/bin/activate
python run_daily.py
```

成功标准：核心步骤均显示成功，最终生成当天 Excel。可选任务失败会在结尾单独列出。

## 重跑单日

```bash
python run_daily.py 20260728
```

同一日期可重复运行；日增表和选股结果均按日期替换。

## 回溯区间

```bash
python run_backfill.py 20260701 20260728
```

回溯会逐个交易日执行完整流水线，耗时和 Tushare 积分消耗较高。旧文件 `run_backfill.py.txt` 不再作为正式入口。

## 单独运行

```bash
python scripts/update_today_all.py 20260728
python scripts/deep_fix_streak.py 20260728
python scripts/fetch_limit_details.py 20260728
python scripts/update_valuation.py 20260728
python scripts/export_report.py 20260728
python scripts/generate_ai_prompt.py 20260728
python scripts/update_fina.py 20260630
```

不要跳过 `deep_fix_streak.py` 后直接生成报告，否则连板梯队会不完整。

## 故障恢复

- API 返回空：不要手工清表；修复 Token、积分或网络后重跑同一日期。
- 核心步骤失败：后续报表不会执行；从 `run_daily.py 日期` 整体重跑最安全。
- PostgreSQL 无法连接：检查服务状态、端口、数据库名和 `.env` URL。
- 某日期策略结果错误：修复源数据后重跑该日期，旧策略记录会整体替换。

## 测试

```bash
source venv/bin/activate
python -m unittest discover -s tests -v
```

测试不连接生产数据库，也不调用真实网络接口。
