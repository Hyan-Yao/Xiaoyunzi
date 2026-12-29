"""Codex 订阅用量（与 Codex CLI 的 /status 同源）：临时起一个 `codex app-server`，用 JSON-RPC 的
account/rateLimits/read 查询。只读，不发起对话、不消耗额度；登录令牌由 Codex 自己读取和刷新。
每次约 1.5 秒，缓存 2 分钟；失败时返回上一次成功的结果（标 stale）。"""
import json
import os
import shutil
import signal
import subprocess
import threading
import time

TTL = 120
TIMEOUT = 20
_lock = threading.Lock()
_cache = {}


def _query():
    exe = shutil.which("codex") or "/usr/local/bin/codex"
    # 独立进程组：codex 是 node 包装脚本，结束时要连同子进程一起收掉
    p = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, start_new_session=True)

    def kill():
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def send(obj):
        p.stdin.write(json.dumps(obj) + "\n")
        p.stdin.flush()

    timer = threading.Timer(TIMEOUT, kill)
    timer.start()
    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "usage", "version": "1"}}})
        for line in p.stdout:
            m = json.loads(line)
            if m.get("id") not in (1, 2):
                continue
            if m.get("error"):
                raise ValueError(m["error"].get("message") or "app-server 报错")
            if m["id"] == 2:
                return m["result"]
            send({"method": "initialized"})
            send({"id": 2, "method": "account/rateLimits/read"})
        raise OSError("codex app-server 没有返回结果（超时或已退出）")
    finally:
        timer.cancel()
        kill()
        p.wait()
        p.stdout.close()
        try:
            p.stdin.close()
        except OSError:
            pass


def _window(mins):
    return {300: "当前会话", 10080: "本周"}.get(mins) or (f"{mins // 1440} 天" if mins >= 1440 else f"{mins // 60} 小时")


def _fetch():
    res = _query()
    main = res["rateLimits"]
    rows = []
    for key, lim in (res.get("rateLimitsByLimitId") or {main.get("limitId"): main}).items():
        for w in (lim.get("primary"), lim.get("secondary")):
            if w:
                label = _window(w.get("windowDurationMins") or 0)
                if key != main.get("limitId"):
                    label += " · " + (lim.get("limitName") or key)
                rows.append({"label": label, "percent": round(w["usedPercent"]), "resets_at": w.get("resetsAt")})
    free = [c for c in (res.get("rateLimitResetCredits") or {}).get("credits") or [] if c.get("status") == "available"]
    return {"plan": main.get("planType"), "limits": rows, "free_resets": len(free),
            "free_reset_expires": min((c["expiresAt"] for c in free if c.get("expiresAt")), default=None)}


def get():
    with _lock:
        if _cache and time.time() - _cache["fetched"] < TTL:
            return dict(_cache)
        try:
            data = _fetch()
        except (OSError, KeyError, TypeError, ValueError) as e:
            return {**_cache, "stale": str(e)} if _cache else {"error": f"读取 Codex 用量失败：{e}"}
        _cache.clear()
        _cache.update(data, fetched=time.time())
        return dict(_cache)


if __name__ == "__main__":
    print(json.dumps(get(), ensure_ascii=False, indent=1))
