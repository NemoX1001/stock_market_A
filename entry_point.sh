#!/bin/bash
set -euo pipefail

# Resolve paths independently of Task Scheduler's current directory.
task_repo="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
task_python="$task_repo/venv/bin/python"
cd -- "$task_repo"
export TZ=Asia/Shanghai
export PYTHONUNBUFFERED=1
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_CONFIG_COUNT
if [ "$#" -eq 0 ]; then
    set -- --scheduled
fi

# Load the bootstrap from a fixed commit, not from possibly edited Python files.
# Existing task action is unchanged; committed policy selects daily/recovery phase.
{
    printf '\n[%s] committed production entry\n' "$(date --iso-8601=seconds)"
    git diff --quiet HEAD -- entry_point.sh || {
        printf '生产入口自身尚未提交，拒绝执行；研究草稿不受此检查影响。\n' >&2
        exit 1
    }
    task_revision="$(git rev-parse --verify 'HEAD^{commit}')"
    git show "${task_revision}:scripts/run_committed_daily.py" |
        "$task_python" -I - --repo "$task_repo" --commit "$task_revision" "$@"
} >> "$task_repo/auto_run.log" 2>&1
