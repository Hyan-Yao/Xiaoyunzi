#!/usr/bin/env python3
"""快照：不看 Claude 说了什么，直接从磁盘找出每条指令期间真正变过的文件。

由 .claude/settings.json 的 hook 调用（stdin 是 hook 的 JSON），轨迹页（trace.py）读取结果：
  snapshot.py start   # UserPromptSubmit：只记时间点，不扫描，不拖慢发消息
  snapshot.py stop    # Stop：记结束时间，转后台扫描
  snapshot.py scan    # 手动更新索引（第一次安装时跑一次）

原理：文件内容、权限或名字一变，系统就更新它的 ctime，所以 ctime 晚于开始时间的就是变过的；删除靠和上次索引比对。
只记文件名、大小、时间和内容指纹，不存内容。结果在 logs/snaps/，可随时删。
只在 config.toml 的 [trace] enabled = true 时工作；扫描范围是 [trace] roots，留空时只扫本仓库。
hook 绝不能影响对话：任何错误都吞掉（写进 error.log），不输出任何东西，退出码恒为 0。
"""
import fcntl
import hashlib
import json
import os
import pickle
import re
import subprocess
import sys
import time
from pathlib import Path

from config import CFG, ROOT

ROOTS = [Path(r).expanduser() for r in CFG["trace"]["roots"]] or [ROOT]
STATE = ROOT / "logs" / "snaps"
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", ".next", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        "site-packages", ".ipynb_checkpoints", ".lake"}
SKIP_PATHS = {str(ROOT / "logs"), str(ROOT / "dashboard.html")}  # 自动生成的
KEEP, HASH_MAX, KEEP_DAYS = 300, 5_000_000, 3
SID = re.compile(r"^[0-9a-f-]{36}$")


def scan(roots):
    """{目录: {文件名: (大小, mtime, ctime)}}"""
    out, todo = {}, [str(r) for r in roots]
    while todo:
        d = todo.pop()
        files = {}
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_symlink() or e.path in SKIP_PATHS:
                            continue
                        if e.is_dir():
                            if e.name not in SKIP:
                                todo.append(e.path)
                        else:
                            s = e.stat()
                            files[e.name] = (s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                    except OSError:
                        pass
        except OSError:
            continue
        out[d] = files
    return out


def digest(path, size):
    if size > HASH_MAX:
        return ""
    try:
        return hashlib.blake2b(Path(path).read_bytes(), digest_size=12).hexdigest()
    except OSError:
        return ""


def removal_time(d):
    """目录 d 里的东西大约什么时候被删：看还存在的最近一层目录的 mtime。"""
    while not os.path.isdir(d):
        d = os.path.dirname(d)
    try:
        return os.stat(d).st_mtime_ns
    except OSError:
        return 0


def save(path, data, binary=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data) if binary else tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


def finish(rec_path=None):
    """扫描一次，更新索引；给了 rec_path 就把这条指令期间的变化写进去。

    几个会话会交错扫描，所以不能只跟「上一次扫描」比。索引里另存三样东西（保留 KEEP_DAYS 天）：
    hist 变过的文件每个版本的 (ctime, 大小, 指纹)；born 文件第一次出现时的 ctime；tomb 被删文件的删除时间。
    """
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        idx_f = STATE / "index.pickle"
        try:
            idx = pickle.loads(idx_f.read_bytes())  # 只由本脚本写入
        except (OSError, pickle.UnpicklingError, EOFError):
            idx = {}
        old, hist, born, tomb = idx.get("files") or {}, idx.get("hist") or {}, idx.get("born") or {}, idx.get("tomb") or {}
        now = scan(ROOTS)
        if old:
            for d, fs in now.items():
                od = old.get(d, {})
                for n, (size, _, c) in fs.items():
                    was = od.get(n)
                    if was and was[2] == c:
                        continue
                    p = os.path.join(d, n)
                    if not was:
                        born[p] = c
                        tomb.pop(p, None)
                    h = hist.setdefault(p, [(was[2], was[0], "")] if was else [])
                    h.append((c, size, digest(p, size)))
                    del h[:-20]
            for d, fs in old.items():
                gone = [n for n in fs if n not in now.get(d, {})]
                if gone:
                    t = removal_time(d)
                    for n in gone:
                        tomb[os.path.join(d, n)] = t
                        hist.pop(os.path.join(d, n), None)
                        born.pop(os.path.join(d, n), None)
        lim = time.time_ns() - KEEP_DAYS * 86400 * 10**9
        hist = {p: h for p, h in hist.items() if h[-1][0] > lim}
        born = {p: c for p, c in born.items() if c > lim}
        tomb = {p: t for p, t in tomb.items() if t > lim}
        changed = []
        if rec_path:
            rec = json.loads(rec_path.read_text())
            a = int(rec["start"] * 1e9)
            b = int(rec["end"] * 1e9) if rec.get("cut") else 1 << 63  # 被打断的：下一条指令之后的变化不算它的
            for p, h in hist.items():
                mine = [x for x in h if a < x[0] <= b]
                if not mine:
                    continue
                before, last = next((x for x in reversed(h) if x[0] <= a), None), mine[-1]
                if born.get(p, 0) > a:
                    changed.append({"p": p, "k": "新建", "n": last[1]})
                elif before and before[1] == last[1] and before[2] and before[2] == last[2]:
                    continue  # 只是碰了一下，内容没变
                else:
                    changed.append({"p": p, "k": "改", "n": last[1], "unsure": not before or (before[1] == last[1] and not (before[2] and last[2]))})
            changed += [{"p": p, "k": "删除", "n": 0} for p, t in tomb.items() if a < t <= b]
            dirs = {}
            for x in changed:
                dirs[os.path.dirname(x["p"])] = dirs.get(os.path.dirname(x["p"]), 0) + 1
            changed.sort(key=lambda x: (dirs[os.path.dirname(x["p"])], x["p"]))  # 成批生成的排后面
            rec.update(done=True, total=len(changed), files=changed[:KEEP], dirs=sorted(dirs.items(), key=lambda x: -x[1])[:30], first=not old)
            if json.loads(rec_path.read_text()).get("end") == rec["end"]:  # 扫描期间又结束了一次，就让后一次来写
                save(rec_path, json.dumps(rec, ensure_ascii=False))
        save(idx_f, pickle.dumps({"files": now, "hist": hist, "born": born, "tomb": tomb}, protocol=5), binary=True)
        return sum(map(len, now.values())), changed


def background(rec_path):
    subprocess.Popen(["nice", "-n", "15", sys.executable, os.path.abspath(__file__), "finish", str(rec_path)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def hook(what):
    now = time.time()
    sid = json.load(sys.stdin).get("session_id", "")
    if not SID.match(sid):
        return
    d = STATE / sid
    last = max(d.glob("*.json"), default=None)
    rec = json.loads(last.read_text()) if last else None
    if what == "start":
        if rec and not rec.get("end"):  # 上一条被打断，没有收到结束信号
            rec.update(end=now, cut=True)
            save(last, json.dumps(rec, ensure_ascii=False))
            background(last)
        save(d / f"{int(now * 1000)}.json", json.dumps({"start": now}))
    elif rec:  # 后台任务会让同一条指令多次结束，以最后一次为准
        rec.update(end=now, done=False)
        rec.pop("cut", None)
        save(last, json.dumps(rec, ensure_ascii=False))
        background(last)


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if not CFG["trace"]["enabled"]:
        if what == "scan":
            print("轨迹没有开启：在 config.toml 里设 [trace] enabled = true")
        return
    if what == "scan":
        t = time.time()
        print(f"索引了 {finish()[0]} 个文件，用时 {time.time() - t:.1f} 秒")
        return
    try:
        if what in ("start", "stop"):
            hook(what)
        elif what == "finish":
            finish(Path(sys.argv[2]))
    except Exception as e:  # noqa: BLE001  hook 出错不能影响对话
        try:
            STATE.mkdir(parents=True, exist_ok=True)
            with open(STATE / "error.log", "a") as f:
                f.write(f"{time.strftime('%F %T')} {what} {e!r}\n")
        except OSError:
            pass


if __name__ == "__main__":
    main()
