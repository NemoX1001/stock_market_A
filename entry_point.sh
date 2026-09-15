#!/bin/bash
set -euo pipefail

# 1. 进入工作目录
cd /home/xin_1001/workspace/stock_data

# 2. 激活虚拟环境
source venv/bin/activate

# 3. 运行大脑脚本，并将日志追加写入到 logs.txt
# date 打印时间戳
echo "========================================" >> auto_run.log
date >> auto_run.log
python -u run_daily.py --auto-commit-running-records >> auto_run.log 2>&1

# 4. 退出
deactivate
