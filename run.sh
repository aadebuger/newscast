#!/usr/bin/env bash
# 在服务器上挂后台跑循环：./run.sh
set -euo pipefail
cd "$(dirname "$0")"

: "${NEWSCAST_LLM_API_KEY:?请先 export NEWSCAST_LLM_API_KEY}"

SESSION="newscast"
INTERVAL="${1:-3600}"

if screen - list | grep -q "\.${SESSION}\b"; then
  echo "已在运行（screen 会话: ${SESSION}）。screen -r ${SESSION} 查看。"
  exit 0
fi

screen -dmS "$SESSION" bash -c "uv run newscast loop --interval ${INTERVAL}"
echo "已启动，每 ${INTERVAL}s 一轮。screen -r ${SESSION} 查看日志。"
