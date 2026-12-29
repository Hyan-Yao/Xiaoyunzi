#!/usr/bin/env bash
# 会话开始时注入今天日期、项目预警、inbox 和最近 daily 概况
cd "$(dirname "$0")/../.." || exit 0
on() { python3 scripts/config.py "$1.enabled" >/dev/null 2>&1; }
limit() { if command -v timeout >/dev/null; then timeout "$@"; else shift; "$@"; fi; }  # macOS 默认没有 timeout

echo "今天是 $(date '+%Y-%m-%d %A')。"
if on canvas; then
  limit 30 python3 scripts/canvas.py --sync 2>/dev/null || echo "（Canvas 同步失败，coursework.md 可能不是最新）"
fi
python3 scripts/dashboard.py >/dev/null 2>&1
python3 scripts/check.py --brief 2>/dev/null || echo "（scripts/check.py 运行失败：需要 Python 3.11+，并检查 projects/）"
if on hpc; then
  limit 45 python3 scripts/hpc.py --brief 2>/dev/null || echo "（scripts/hpc.py 运行失败）"
fi
[ -s inbox.md ] && echo "inbox 条目数：$(grep -c '^- ' inbox.md)"
last_daily=$(find daily -name '*.md' ! -name "$(date +%F).md" 2>/dev/null | sort | tail -1)
if [ -n "$last_daily" ]; then
  echo "最近一份 daily：$last_daily（未勾选项 $(grep -c '^ *- \[ \]' "$last_daily")）"
fi
exit 0
