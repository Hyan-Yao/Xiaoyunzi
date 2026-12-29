"""远程访问流量（只读），给悬浮终端主页的「用量」用。
- Dev Tunnel：`devtunnel limits --json`，账号级额度（所有隧道共用）。每次约 3 秒，缓存 10 分钟。
- Tailscale：`tailscale metrics print` 的收发字节数，自 tailscaled 启动起累计（整机，含 SSH 等），没有额度；缓存 60 秒。
两边各自取数、各自报错；失败时返回上一次成功的结果（标 stale）。"""
import json
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

DEVTUNNEL = shutil.which("devtunnel") or Path.home() / ".local" / "bin" / "devtunnel"


def _run(*cmd, timeout=20):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise OSError((r.stderr or r.stdout).strip()[:200] or f"退出码 {r.returncode}")
    return r.stdout


def _devtunnel():
    out = _run(DEVTUNNEL, "limits", "--json")
    d = json.loads(out[out.index("{"):])
    m = re.match(r"(.+?)\s*\((\d+)%\)", d["current"])
    if not m:
        raise ValueError("无法解析 " + d["current"])
    # resetsAfter 是本机时区、不带时区标记，转成带偏移的 ISO
    reset = datetime.strptime(d["resetsAfter"], "%Y-%m-%d %I:%M %p").astimezone()
    return {"used": m[1], "limit": d["limit"], "percent": int(m[2]), "resets_at": reset.isoformat()}


def _tailscale():
    total = {"inbound": 0, "outbound": 0}
    found = re.findall(r"^tailscaled_(inbound|outbound)_bytes_total\{[^}]*\}\s+(\S+)", _run("tailscale", "metrics", "print"), re.M)
    if not found:
        raise ValueError("没有流量计数")
    for way, n in found:
        total[way] += int(float(n))
    usec = _run("systemctl", "show", "tailscaled", "-p", "ActiveEnterTimestampMonotonic", "--value").strip()
    since = time.time() - time.monotonic() + int(usec) / 1e6
    return {"rx": total["inbound"], "tx": total["outbound"], "since": since}


_SRC = {"devtunnel": (_devtunnel, 600), "tailscale": (_tailscale, 60)}
_lock = {k: threading.Lock() for k in _SRC}
_cache = {}


def _one(name):
    fetch, ttl = _SRC[name]
    with _lock[name]:
        old = _cache.get(name)
        if old and time.time() - old["fetched"] < ttl:
            return old
        try:
            _cache[name] = {**fetch(), "fetched": time.time()}
            return _cache[name]
        except (OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
            return {**old, "stale": str(e)} if old else {"error": str(e)}


def get():
    with ThreadPoolExecutor(len(_SRC)) as ex:
        return dict(zip(_SRC, ex.map(_one, _SRC)))


if __name__ == "__main__":
    print(json.dumps(get(), ensure_ascii=False, indent=1))
