#!/usr/bin/env python3
"""读取 config.toml（不进 git；模板见 config.example.toml），缺省项用 DEFAULTS 补齐。

用法：
  python3 scripts/config.py                 # 打印生效的配置（JSON）
  python3 scripts/config.py canvas.enabled  # 打印单个值；布尔值同时用退出码表示（true=0，false=1）

环境变量 JARVIS_CONFIG 可指定另一个配置文件。仅依赖标准库（tomllib 需要 Python 3.11+）。
"""
import copy
import json
import os
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
PATH = Path(os.environ.get("JARVIS_CONFIG") or ROOT / "config.toml").expanduser()

DEFAULTS = {
    "assistant": {"name": "小允子", "user": "", "timezone": "", "work_hours": "8:30–18:00", "claude": "claude"},
    "web": {"port": 8765, "allowed_hosts": [], "urls": []},
    "terminal": {"enabled": False, "port": 8766},
    "mail": {"to": "", "from": "", "host": "", "port": 587, "security": "starttls", "user": "",
             "password_file": ".secrets/smtp_password"},
    "google": {"enabled": False, "email": ""},
    "canvas": {"enabled": False, "url": "", "token_file": ".secrets/canvas_token"},
    "hpc": {"enabled": False, "hosts": [], "master_max_days": 0},
    "share": {"enabled": False, "port": 8791, "url": ""},
    "traffic": {"enabled": False},
    "trace": {"enabled": False, "roots": []},
    "notion": {"database_url": ""},
}


def load(path=PATH):
    cfg = copy.deepcopy(DEFAULTS)
    if path.exists():
        user = tomllib.loads(path.read_text(encoding="utf-8"))
        for section, values in user.items():
            if section not in cfg or not isinstance(values, dict):
                raise SystemExit(f"{path.name}：未知的配置段 [{section}]")
            for key, value in values.items():
                if key not in cfg[section]:
                    raise SystemExit(f"{path.name}：[{section}] 里没有 {key} 这个配置项")
                if type(value) is not type(cfg[section][key]):
                    raise SystemExit(f"{path.name}：[{section}] {key} 的类型应为 {type(cfg[section][key]).__name__}")
                cfg[section][key] = value
    return cfg


CFG = load()


def tz():
    """配置的时区；留空时用系统时区。"""
    name = CFG["assistant"]["timezone"]
    return ZoneInfo(name) if name else datetime.now().astimezone().tzinfo


def secret_path(value):
    p = Path(value).expanduser()
    return p if p.is_absolute() else ROOT / p


def git_commit(paths, message):
    """只提交给定路径；没有改动、被忽略或没配置 git 身份时什么也不做。"""
    subprocess.run(["git", "add", "-A", "--", *paths], cwd=ROOT, capture_output=True)
    r = subprocess.run(["git", "commit", "-q", "-m", message, "--", *paths], cwd=ROOT, capture_output=True, text=True)
    if r.returncode and "tell me who you are" in r.stderr:
        print("自动提交失败：请先设置 git config user.name / user.email", file=sys.stderr)


def main():
    if len(sys.argv) < 2:
        print(json.dumps(CFG, ensure_ascii=False, indent=1))
        return 0
    value = CFG
    for part in sys.argv[1].split("."):
        if not isinstance(value, dict) or part not in value:
            print(f"没有这个配置项：{sys.argv[1]}", file=sys.stderr)
            return 2
        value = value[part]
    if isinstance(value, bool):
        print("true" if value else "false")
        return 0 if value else 1
    print(value if isinstance(value, (str, int)) else json.dumps(value, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
