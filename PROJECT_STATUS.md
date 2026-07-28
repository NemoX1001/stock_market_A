# 项目状态

最后更新：2026-07-28

## 当前结论

项目已完成第一轮架构梳理、安全整改、数据库完整性治理和单日生产验收。正式入口为 `run_daily.py`，当前采用交易日收盘后手动运行方式。自动定时调度不在当前范围内。

## 生产基线

- 数据库：PostgreSQL 16.14 / `stock_db`
- 数据源：Tushare Pro；涨停分钟数据可选使用 BaoStock
- 最近验收交易日：`20260728`
- 数据库备份：`backups/stock_db_before_integrity_20260728_180325.dump`
- 备份状态：`pg_restore --list` 与 SHA-256 均通过
- 核心唯一索引：7 个，全部 `unique / valid / ready`
- 自动化测试：6 个单元测试通过
- Excel 验收：13 个工作表均可渲染，公式错误扫描为 0

## 20260728 验收数据

| 数据集 | 行数 |
|---|---:|
| `daily_price` | 5,524 |
| `daily_basic` | 5,524 |
| `stock_moneyflow` | 5,194 |
| `top_list` | 85 |
| `top_list_detail` | 909 |
| `index_daily` | 5 |
| `limit_details` | 73 |
| `strategy_picks` | 736 |
| `fina_indicator`（20260331） | 5,273 |

## 已完成能力

- 配置统一由 `.env` 管理，源码不再保存真实 Token 或数据库密码。
- 每日分区采用事务替换，同一日期可安全重跑。
- 日行情补齐复权因子、涨跌停价和涨停状态。
- 财务更新保留完整字段，并按公告日避免历史数据穿越。
- 数据库完成备份、重复清理和唯一索引迁移。
- BaoStock 具有 Socket 超时、总时间预算和记录数上限，失败时自动降级。
- 报表总览图、辅助数据范围和金额单位已修正。

## 当前限制

- “回调低吸”仍使用原规则：20260728 共 652 条，占全部策略结果 88.6%。策略优化已暂停，等待后续讨论。
- 当前 Tushare 账号无 `limit_list_ths` / `kpl_list` 权限；本次 73 条涨停详情中，7 条一字板为本地推演，66 条封板时间未知。
- 根目录旧测试脚本曾保存 AWS 访问凭据，源码已改为 AWS SDK 默认凭据链；旧凭据仍必须在 AWS IAM 中禁用/轮换。
- `limit_details` 历史仍有缺口，不应在没有可靠数据源时盲目回填。
- `top_list` 保留 14 个字段存在差异的同业务键记录组；`top_list_detail` 尚无可靠天然唯一键。
- 数据库备份尚未做独立测试库恢复演练，也未复制到异盘。
- 本地 Git 仓库已经初始化，尚未建立首个基线提交，也没有远程仓库。

## 下一步

1. 审阅待跟踪文件并提交安全的首个 Git 基线。
2. 轮换曾经暴露的 Tushare Token 和 AWS 访问密钥；如数据库密码曾复用，也一并轮换。
3. 在独立测试数据库执行备份恢复演练，并增加异盘备份。
4. 增加 PostgreSQL 集成测试、接口模拟和报表关键数据对账。
5. 完成上述工程治理后，再讨论策略口径与回测方案。

## 日常操作

```bash
cd /home/xin_1001/workspace/stock_data
source venv/bin/activate
python run_daily.py YYYYMMDD
```

详细流程与故障处理见 `docs/OPERATIONS.md` 和 `docs/PIPELINE.md`。
