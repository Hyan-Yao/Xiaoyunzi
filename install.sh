#!/usr/bin/env bash
# 初始化。可重复运行，不覆盖已有文件。
#   ./install.sh             生成 config.toml、inbox.md，并防止个人数据被推到公开仓库
#   ./install.sh --demo      另外放入 3 个虚构示例项目
#   ./install.sh --systemd   安装并启动 systemd 用户服务（按 config.toml 决定装哪些）
#   ./install.sh --systemd --force   覆盖已存在的同名单元
set -euo pipefail
cd "$(dirname "$0")"
demo=0 units=0 force=0
for a in "$@"; do case "$a" in
  --demo) demo=1 ;; --systemd) units=1 ;; --force) force=1 ;;
  *) echo "未知参数：$a" >&2; exit 2 ;;
esac; done

PY=$(command -v python3) || { echo "需要 Python 3.11+" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "需要 Python 3.11+，当前是 $("$PY" -V)" >&2; exit 1; }

[ -e config.toml ] || { cp config.example.toml config.toml; echo "已生成 config.toml"; }
[ -e inbox.md ] || { printf '# Inbox\n' > inbox.md; echo "已生成 inbox.md"; }
mkdir -p .secrets && chmod 700 .secrets
command -v claude >/dev/null || echo "提示：没找到 claude 命令，斜杠命令、早报和网页终端需要 Claude Code"
{ git config user.name && git config user.email; } >/dev/null || echo "提示：请设置 git config user.name / user.email，否则网页编辑无法自动提交"

# 项目文件会提交进本仓库的 git 历史，所以不能让它们被顺手推到公开的上游
if git remote get-url origin 2>/dev/null | grep -qi '/xiaoyunzi' && ! git remote | grep -qx upstream; then
  git remote rename origin upstream
  git remote set-url --push upstream DISABLED
  echo "已把 origin 改名为 upstream 并禁止推送。要备份，请自己建一个私有仓库作为 origin"
fi

if [ $demo = 1 ]; then
  "$PY" - <<'PY'
import re
from datetime import date, timedelta
from pathlib import Path
for src in sorted(Path("examples/projects").glob("*.md")):
    dst = Path("projects") / src.name
    if dst.exists():
        continue
    day = lambda m: str(date.today() + timedelta(days=int(m.group(1))))
    dst.write_text(re.sub(r"\{D([+-]\d+)\}", day, src.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"已放入 {dst}")
PY
fi

if [ $units = 1 ]; then
  command -v systemctl >/dev/null || { echo "没有 systemd，请手动运行 python3 scripts/serve.py" >&2; exit 1; }
  dir="${JARVIS_UNIT_DIR:-$HOME/.config/systemd/user}"
  on() { "$PY" scripts/config.py "$1.enabled" >/dev/null; }
  list=(jarvis-dashboard.service); start=(jarvis-dashboard.service)
  if on terminal; then list+=(jarvis-term.service); start+=(jarvis-term.service); fi
  if on share; then list+=(jarvis-share.service); start+=(jarvis-share.service); fi
  if [ -n "$("$PY" scripts/config.py mail.host)" ]; then
    list+=(jarvis-morning.{service,timer} jarvis-weekly.{service,timer}); start+=(jarvis-morning.timer jarvis-weekly.timer)
  fi
  if on hpc; then list+=(jarvis-hpc.{service,timer}); start+=(jarvis-hpc.timer); fi
  if [ $force = 0 ]; then
    for u in "${list[@]}"; do
      [ ! -e "$dir/$u" ] || { echo "$dir/$u 已存在，没有改动任何单元。确认要覆盖请加 --force" >&2; exit 1; }
    done
  fi
  mkdir -p "$dir"
  for u in "${list[@]}"; do
    ROOT="$PWD" PYTHON="$PY" "$PY" - "deploy/$u" "$dir/$u" <<'PY'
import os, sys
sys.path.insert(0, "scripts")
from config import CFG
tz = CFG["assistant"]["timezone"]
text = open(sys.argv[1], encoding="utf-8").read()
for key, value in {"ROOT": os.environ["ROOT"], "PYTHON": os.environ["PYTHON"], "PATH": os.environ["PATH"], "TZ": f" {tz}" if tz else ""}.items():
    text = text.replace(f"@{key}@", value.replace("%", "%%"))
open(sys.argv[2], "w", encoding="utf-8").write(text)
PY
    echo "已写入 $dir/$u"
  done
  if [ -z "${JARVIS_UNIT_DIR:-}" ]; then
    systemctl --user daemon-reload
    systemctl --user enable --now "${start[@]}"
  fi
fi
echo "完成。启动工作台：python3 scripts/serve.py"
