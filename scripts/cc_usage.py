"""Claude Code 订阅用量（与 CLI 的 /usage 同源）：用本机 ~/.claude/.credentials.json 的 OAuth 令牌
查 api.anthropic.com/api/oauth/usage。令牌由正在运行的 Claude Code 自己刷新，这里每次重读、只读不写。
结果缓存 60 秒，接口失败时返回上一次成功的结果（标 stale）。"""
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

CRED = Path.home() / ".claude" / ".credentials.json"
URL = "https://api.anthropic.com/api/oauth/usage"
TTL = 60
_lock = threading.Lock()
_cache = {"t": 0.0, "data": None}


def _fetch():
    oauth = json.loads(CRED.read_text())["claudeAiOauth"]
    req = urllib.request.Request(URL, headers={
        "Authorization": "Bearer " + oauth["accessToken"],
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "claude-code",
    })
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = json.load(r)
    rows = []
    for lim in raw.get("limits") or []:
        scope = ((lim.get("scope") or {}).get("model") or {}).get("display_name")
        label = {"session": "当前会话", "weekly_all": "本周 · 全部模型"}.get(lim.get("kind")) \
            or (f"本周 · {scope}" if scope else lim.get("kind", ""))
        rows.append({"label": label, "percent": lim.get("percent") or 0,
                     "severity": lim.get("severity") or "normal", "resets_at": lim.get("resets_at")})
    if not rows:  # 旧格式兜底
        for key, label in (("five_hour", "当前会话"), ("seven_day", "本周 · 全部模型")):
            w = raw.get(key)
            if w:
                rows.append({"label": label, "percent": round(w.get("utilization") or 0),
                             "severity": "normal", "resets_at": w.get("resets_at")})
    return {"plan": oauth.get("subscriptionType"), "tier": oauth.get("rateLimitTier"), "limits": rows}


def get():
    with _lock:
        now = time.time()
        if _cache["data"] and now - _cache["t"] < TTL:
            return {**_cache["data"], "fetched": _cache["t"]}
        try:
            data = _fetch()
        except (OSError, KeyError, ValueError, urllib.error.URLError) as e:
            if _cache["data"]:
                return {**_cache["data"], "fetched": _cache["t"], "stale": str(e)}
            return {"error": f"读取用量失败：{e}"}
        _cache.update(t=now, data=data)
        return {**data, "fetched": now}


if __name__ == "__main__":
    print(json.dumps(get(), ensure_ascii=False, indent=1))
