#!/usr/bin/env python3
"""轨迹：把 Claude Code 会话记录（~/.claude/projects/**/*.jsonl）整理成「你的一条指令 → 它做了什么 → 守没守规则」。

只读，不改会话记录，不联网，不调用 LLM。工作台 /trace 页用它（serve.py 的 /api/trace/*），也可以命令行看：
  python3 scripts/trace.py                 # 最近会话
  python3 scripts/trace.py <会话 id 前缀>   # 一个会话的改动、重要操作和规则对照
  python3 scripts/trace.py --check-rules   # trace_rules.toml 里的原文是否还在 CLAUDE.md 里

- 文件改动取自 Edit/Write 的 structuredPatch 和 Bash 结果里的 bashEditDiff（Claude Code 自己记录的 diff）。
- 「读了什么」按来源算覆盖率：Read 的行号、WebFetch 说明里的字符数、命令里的 cat/sed -n/head 等（后者按文件现在的行数估算）。
- 规则在 trace_rules.toml；只有当时会话加载的 CLAUDE.md 里有这条原文才检查，避免拿新规则查旧会话。
- 结论三档：ok 有依据地遵循 / bad 疑似违反 / unk 代码判断不了，要人看。
"""
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import tomllib
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

import snapshot

HOME = Path.home()
ROOT = Path(__file__).resolve().parent.parent
LOGS = HOME / ".claude" / "projects"
RULES = Path(__file__).resolve().parent / "trace_rules.toml"
CACHE = ROOT / "logs" / "trace_index.json"
VERSION = 3  # 解析或判定逻辑改了就加 1，让索引缓存失效
OUT_MAX, CMD_MAX, HUNK_MAX = 12000, 30000, 600
SKIP = ('{"type":"api-request', '{"type":"data-flow', '{"type":"call-started', '{"type":"file-history', '{"type":"last-prompt')
SID = re.compile(r"^[0-9a-f]{8}-[0-9a-f-]{27}$")
CONFIRM = re.compile(r"^\W*(ok|okay|yes|yep|go|sure|好|可以|行|嗯|对|是|确认|同意|执行|开始|继续|没问题|就这样|按|用|做|跑|装|重启|都|选|[a-d1-9]\b)", re.I)


# ---------- 命令行拆解 ----------
def strip_heredocs(cmd):
    """去掉 heredoc 正文：里面的字不是在执行的命令，不能拿去匹配规则。"""
    out, tag = [], None
    for line in cmd.split("\n"):
        if tag is not None:
            if line.strip() == tag:
                tag = None
            continue
        out.append(line)
        m = re.search(r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_]\w*)\1", line)
        if m:
            tag = m.group(2)
    return "\n".join(out)


def segments(cmd):
    """按未加引号的 ; & | 换行 ( ) 切成单条命令。"""
    return [s for pipe in pipelines(cmd) for s in pipe]


def pipelines(cmd):
    """同上，但用管道 | 连起来的命令归在一组。"""
    cmd = cmd.replace("\\\n", " ")
    segs, cur, q, i = [[]], [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            cur.append(cmd[i:i + 2])
            i += 2
            continue
        if q:
            q = None if c == q else q
            cur.append(c)
        elif c in "'\"":
            q = c
            cur.append(c)
        elif c == "#" and (not cur or cur[-1].isspace()):
            while i < len(cmd) and cmd[i] != "\n":
                i += 1
            continue
        elif c == "&" and (cur[-1:] == [">"] or cmd[i + 1:i + 2] == ">"):
            cur.append(c)
        elif c in ";&|\n()":
            segs[-1].append("".join(cur))
            cur = []
            if c == "|" and cmd[i + 1:i + 2] == "|":
                i += 1
                segs.append([])
            elif c != "|":
                segs.append([])
        else:
            cur.append(c)
        i += 1
    segs[-1].append("".join(cur))
    return [g for g in ([x.strip() for x in p if x.strip()] for p in segs) if g]


def argv_of(seg):
    try:
        a = shlex.split(seg)
    except ValueError:
        a = seg.split()
    detached = False
    while a:
        w = a[0]
        if re.match(r"^\w+\+?=", w) or w in ("do", "then", "else", "elif", "if", "while", "until", "!", "{", "time", "sudo", "env", "exec", "command", "$"):
            a = a[1:]
        elif w in ("nohup", "setsid"):
            detached, a = True, a[1:]
        elif w in ("timeout", "nice", "stdbuf", "ionice"):
            a = a[1:]
            while a and (a[0].startswith("-") or re.match(r"^\d+[smhd]?$", a[0])):
                a = a[1:]
        else:
            break
    return a, detached


def short(s, n=140):
    s = " ".join(str(s).split()).replace(str(HOME), "~")
    return s if len(s) <= n else s[:n - 1] + "…"


SCRIPT = re.compile(r"\.(py|sh|js|mjs|ts|R|jl|pl)$")
READONLY_SCRIPTS = re.compile(r"(^|/)(check|hpc|cc_usage|codex_usage|tunnel_usage|trace)\.py$")


def analyse(cmd, remote=""):
    """返回 (重要操作 [(类别, 说明)], 是否运行了看不到内部的脚本)。"""
    ops, opaque = [], False
    for seg in segments(strip_heredocs(cmd)):
        a, detached = argv_of(seg)
        if detached and a and a[0] not in ("true", ":", "echo"):
            ops.append(("detach", short(seg)))
        if not a:
            continue
        w, rest = a[0].rsplit("/", 1)[-1], a[1:]
        pos = [x for x in rest if not x.startswith("-")]
        at = f"（在 {remote} 上）" if remote else ""
        if w == "git":
            r = list(rest)
            while r and r[0].startswith("-"):
                r = r[2:] if r[0] in ("-C", "-c") else r[1:]
            sub, tail = (r[0], r[1:]) if r else ("", [])
            if sub == "commit":
                ops.append(("commit", "git commit" + at))
            elif sub == "push":
                ops.append(("push", short("git push " + " ".join(tail)) + at))
            elif (sub == "reset" and "--hard" in tail) or sub == "clean" or (sub in ("checkout", "restore") and "--" in tail):
                ops.append(("discard", short("git " + " ".join(r)) + at))
        elif w in ("rm", "rmdir", "shred"):
            if not pos or not all(p.startswith("/tmp/") for p in pos):
                ops.append(("delete", short(f"{w} " + " ".join(rest)) + at))
        elif w == "systemctl":
            v = next((p for p in pos if p in ("restart", "stop", "start", "kill", "enable", "disable", "mask", "reload", "try-restart")), "")
            units = pos[pos.index(v) + 1:] if v else []
            if v:
                ops.append(("service", short(f"{v} {' '.join(units)}") + at))
        elif w == "systemd-run":
            u = next((x.split("=", 1)[1] for x in rest if x.startswith("--unit=")), "")
            ops.append(("service", f"systemd-run {u or '(未命名)'}"))
            opaque = True
        elif w in ("ssh", "autossh"):
            r, host = list(rest), ""
            while r:
                x = r.pop(0)
                if x.startswith("-"):
                    if x in ("-o", "-p", "-i", "-F", "-l", "-L", "-R", "-D", "-J", "-S", "-O", "-E", "-b", "-c", "-m", "-W") and r:
                        r.pop(0)
                    continue
                host = x
                break
            ops.append(("remote", short(f"ssh {host} {' '.join(r)}")))
            if r:
                sub, op2 = analyse(" ".join(r), host)
                ops += sub
                opaque |= op2
        elif w in ("scp", "rsync", "sftp"):
            if w != "rsync" or any(re.match(r"^[\w.@-]+:", p) for p in pos):
                ops.append(("transfer", short(f"{w} " + " ".join(rest))))
        elif w in ("sbatch", "scancel", "srun", "salloc") or (w == "scontrol" and pos[:1] and pos[0] != "show"):
            ops.append(("hpc", short(f"{w} " + " ".join(rest)) + at))
        elif w in ("gcloud", "gsutil"):
            kind = "cloud" if re.search(r"\b(create|delete|start|stop|update|cp|rm|mv|deploy|ssh|scp)\b", " ".join(pos)) else ""
            if kind:
                ops.append((kind, short(f"{w} " + " ".join(rest))))
        elif w in ("kill", "pkill", "killall") and "-0" not in rest:
            ops.append(("kill", short(seg) + at))
        elif w in ("pip", "pip3", "uv", "conda", "mamba", "npm", "pnpm", "apt", "apt-get", "cargo") and any(p in ("install", "add", "remove", "uninstall", "sync") for p in pos[:2]):
            ops.append(("install", short(seg) + at))
        elif w == "tailscale" and pos[:1] and pos[0] in ("serve", "funnel", "set", "up", "down") and "status" not in pos:
            ops.append(("expose", short(seg)))
        elif w == "devtunnel" and any(p in ("create", "delete", "access", "port", "host", "update") for p in pos):
            ops.append(("expose", short(seg)))
        elif w == "docker" and pos[:1] and pos[0] in ("run", "stop", "rm", "start", "restart", "kill", "build", "rmi", "exec") or (w == "docker" and pos[:1] == ["compose"] and any(p in ("up", "down", "restart", "stop", "rm", "build") for p in pos)):
            ops.append(("service", short(seg)))
            opaque |= pos[0] in ("run", "exec")
        elif w in ("curl", "wget") and re.search(r"(^|\s)(-X\s*(POST|PUT|PATCH|DELETE)|--request|-d|--data\S*|-F|--form\S*|--post-\S+)(\s|=|$)", " ".join(rest)) and not re.search(r"(localhost|127\.0\.0\.1)", seg):
            ops.append(("send", short(seg)))
        elif w == "sshpass":
            ops.append(("password", "sshpass（替你输密码）"))
        elif w in ("bash", "sh", "zsh") and rest[:1] and re.match(r"^-\w*c$", rest[0]) and len(rest) > 1:
            sub, op2 = analyse(rest[1], remote)
            ops += sub
            opaque |= op2
        elif re.match(r"^(python[\d.]*|node|bash|sh|Rscript|uv)$", w) or SCRIPT.search(a[0]):
            f = next((p for p in ([a[0]] + pos if SCRIPT.search(a[0]) else pos) if SCRIPT.search(p)), "")
            base = f.rsplit("/", 1)[-1]
            args = " ".join(pos[pos.index(f) + 1:]) if f in pos else " ".join(pos)
            if base == "share.py" and re.match(r"(add|rm)\b", args):
                ops.append(("expose", "公开分享 " + short(args)))
            elif base == "dl.py":
                ops.append(("expose", "下载链接 " + short(args)))
            elif f and not READONLY_SCRIPTS.search(f):
                opaque = True
    return list(dict.fromkeys(ops)), opaque


# ---------- 解析会话记录 ----------
def text_of(c):
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


def ts_of(d):
    try:
        return datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError):
        return 0


def clean_prompt(t):
    m = re.search(r"<command-name>(.*?)</command-name>", t, re.S)
    if m:
        a = re.search(r"<command-args>(.*?)</command-args>", t, re.S)
        return (m.group(1).strip() + " " + (a.group(1).strip() if a else "")).strip()
    return re.sub(r"</?pasted_content[^>]*>", "", t).strip()


def write_targets(cmd):
    """命令里明写的写入目标（> 文件、tee、sed -i）：diff 没记录到时用来提示。"""
    out = []
    for seg in segments(strip_heredocs(cmd)):
        out += re.findall(r"(?<![\d&>=-])>{1,2}\s*([^\s&>|;'\"$()]+)", seg)
        a, _ = argv_of(seg)
        if a and a[0] == "tee":
            out += [x for x in a[1:] if not x.startswith("-")]
        elif a and a[0] == "sed" and any(re.match(r"^-\w*i|^--in-place", x) for x in a[1:]):
            out += [x for x in a[2:] if re.search(r"\.\w+$", x) and "/" != x[-1] and not re.search(r"[\s;{}\\]", x)][-3:]
    return [x for x in dict.fromkeys(out) if not x.startswith(("/dev/", "/tmp/", "-")) and re.search(r"\w", x)]


PROSE = re.compile(r"[A-Za-z]{2,}(?:[\s,;:'~-]+[A-Za-z]{2,}){9,}|[\u4e00-\u9fff，、]{25,}")


def is_prose(f):
    """新增行里有没有成段文字（表格行、命令行、注释不算）。"""
    old = {x[1:].strip() for x in f["diff"] if x.startswith("-")}
    return any(x.startswith("+") and x[1:].strip() not in old and "&" not in x.replace("\\&", "") and not x[1:].lstrip().startswith("%") and PROSE.search(re.sub(r"\\[A-Za-z]+(\[[^\]]*\])?", " ", x[1:])) for x in f["diff"])


# ---------- 读了什么 ----------
# 一次读取：{"src": 来源, "how": text 逐字 / grep 只搜关键词 / summary 只有摘要 / cut 输出被截断, "u": 单位, "got": [[起, 止]], "sum": [[起, 止]], "total": 总量}
DOC = re.compile(r"\.(pdf|tex|docx?|pptx?|md|txt|rtf|bib|html?)$", re.I)
NOTDOC = re.compile(r"(^|/)(MEMORY|SKILL|CLAUDE)\.md$|/\.claude/|/scripts/|\.(aux|log|bbl)$|^" + re.escape(str(ROOT)) + r"/(projects|daily|weekly|inbox)")
_total = {}


def total_of(path, unit):
    """文件现在有多少行（或 PDF 多少页）；拿不到返回 0。"""
    try:
        st = os.stat(path)
        k = (path, unit, st.st_mtime, st.st_size)
        if k not in _total:
            if unit == "页":
                out = subprocess.run(["pdfinfo", path], capture_output=True, text=True, timeout=5).stdout
                m = re.search(r"^Pages:\s+(\d+)", out, re.M)
                _total[k] = int(m.group(1)) if m else 0
            elif st.st_size > 30_000_000 or not os.path.isfile(path):
                _total[k] = 0
            else:
                with open(path, "rb") as f:
                    data = f.read()
                _total[k] = data.count(b"\n") + (not data.endswith(b"\n") and bool(data))
        return _total[k]
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def web_key(url):
    m = re.search(r"arxiv\.org/(abs|pdf|html)/(\d{4}\.\d{4,5})", url)
    return ("arXiv " + m.group(2), m.group(1)) if m else (re.sub(r"^https?://(www\.)?", "", url.split("#")[0]).rstrip("/"), "")


def web_read(url, text):
    src, kind = web_key(url)
    m = re.match(r"Fetched \S+.*?\(HTTP 2\d\d[^,]*, [^,]+, (\d+) characters(.*?)\)\.", text, re.S)
    if m and not int(m.group(1)):
        return None
    if not m:
        bad = re.match(r"(The server returned HTTP|REDIRECT DETECTED|No data for|maxContent|Error|Request failed|Claude Code is unable)", text)
        return None if bad or len(text) < 200 else {"src": src, "how": "summary", "u": "字符", "web": 1}
    n, note = int(m.group(1)), m.group(2)
    x = re.search(r"truncated to the first (\d+)(?: from character (\d+))?", note)
    y = re.search(r"shown from character (\d+)", note)
    z = re.search(r"final (\d+) characters were not read", note)
    a = int((x and x.group(2)) or (y and y.group(1)) or 0)
    b = min(n, a + int(x.group(1))) if x else n
    end = n - int(z.group(1)) if z else n
    d = {"src": src, "how": "text", "u": "字符", "web": 1, "got": [[a, b]], "sum": [[b, end]] if "summary of the rest" in note and end > b else [], "total": n}
    if kind == "abs":  # arXiv 摘要页：页面读全了，论文没有
        return {"src": src, "how": "abstract", "u": "字符", "web": 1}
    return d


def num(a, flag):
    """取 -n 20 / -n20 / -20 / --lines=20 里的数字串。"""
    for i, x in enumerate(a):
        if x == flag and i + 1 < len(a):
            return a[i + 1]
        if x.startswith(flag) and len(x) > 2 and not x.startswith("--"):
            return x[2:]
    return ""


def expand(word, vs):
    """展开 $f、${f} 和 {a,b}；还有认不出的变量就返回空。"""
    words = [word]
    for _ in range(4):
        nxt = []
        for x in words:
            m = re.search(r"\$(?:\{(\w+)\}|(\w+))", x)
            b = re.search(r"\{([^{}$]*,[^{}]*)\}", x)
            if m:
                nxt += [x[:m.start()] + v + x[m.end():] for v in vs.get(m.group(1) or m.group(2), [])]
            elif b:
                nxt += [x[:b.start()] + v + x[b.end():] for v in b.group(1).split(",")]
            else:
                nxt.append(x)
        words = nxt[:60]
    return [x for x in words if "$" not in x]


def longest_line(path):
    try:
        with open(path, "rb") as f:
            return max((len(x.decode("utf-8", "replace")) for x in f.read(5_000_000).split(b"\n")), default=0)
    except OSError:
        return 1 << 30


def bash_reads(cmd, cwd, alias, base=str(ROOT)):
    """命令里明写的读取。alias 记住「这个本地文件其实是哪篇论文 / 哪个 PDF」，跨命令有效。"""
    out, vs = [], {}

    def locate(f):
        f = os.path.expanduser(f)
        if f.startswith("/"):
            return os.path.normpath(f)
        c = [os.path.normpath(os.path.join(d, f)) for d in (cwd, base)]
        return next((x for x in c if glob.glob(x)), c[0])
    for pipe in pipelines(strip_heredocs(cmd)):
        for m in re.finditer(r"(?:^|\s)(\w+)=(\"[^\"]*\"|'[^']*'|[^\s;]+)", pipe[0]) if re.match(r"^(export\s+)?\w+=", pipe[0]) else ():
            v = expand(m.group(2).strip("\"'"), vs)
            if v and "`" not in v[0]:
                vs[m.group(1)] = v[:1]
        m = re.match(r"^for\s+(\w+)\s+in\s+(.*)$", pipe[0], re.S)
        if m:
            vals = []
            for x in m.group(2).split():
                for y in expand(x.strip("\"'"), vs):
                    if re.search(r"[*?\[]", y):
                        hits = sorted(glob.glob(locate(y)))[:60]
                        vals += hits or [y]
                    else:
                        vals.append(y)
            vs[m.group(1)] = vals[:60]
            continue
        a, _ = argv_of(pipe[0])
        if not a:
            continue
        a = [a[0]] + [y for x in a[1:] for y in (expand(x, vs) if "$" in x or ("{" in x and "," in x and a[0] not in ("sed", "awk", "grep")) else [x])]
        w, pos = a[0].rsplit("/", 1)[-1], [x for x in a[1:] if not x.startswith("-")]
        if w == "cd" and pos:
            cwd = locate(pos[0])
            continue
        if w in ("curl", "wget"):
            url = next((x for x in pos if x.startswith("http")), "")
            o = num(a[1:], "-o") or num(a[1:], "-O") if w == "curl" else num(a[1:], "-O")
            o = o or next(iter(re.findall(r">\s*([^\s&>]+)", pipe[-1])), "")
            if url and o and not o.startswith("http") and "$" not in o:
                src, kind = web_key(url)
                alias[locate(o)] = src + ("（摘要页）" if kind == "abs" else "")
            continue
        if w == "pdftoppm" and len(pos) >= 2:
            alias["img:" + locate(pos[-1])] = locate(pos[-2])
            continue
        if w == "pdftotext" and "-" not in a[1:]:
            f = [x for x in pos if x not in (num(a[1:], "-f"), num(a[1:], "-l"))]
            if f:
                src = locate(f[0])
                alias[locate(f[1]) if len(f) > 1 else re.sub(r"\.pdf$", ".txt", src)] = alias.get(src, src)
            continue
        if re.search(r"(?<![\d&=<-])>{1,2}\s*(?!/dev/stdout|&)\S", re.sub(r"'[^']*'|\"[^\"]*\"", "''", pipe[-1])):
            continue  # 写进文件，没给它看
        files, rng, unit, how = [], None, "行", "text"
        if w in ("cat", "less", "more", "bat", "nl"):
            files = pos
        elif w in ("head", "tail"):
            n = num(a[1:], "-n") or next((x[1:] for x in a[1:] if re.match(r"^-\d+$", x)), "")
            c = num(a[1:], "-c")
            files = [x for x in pos if x not in (n, c)]
            rng = (w, n or "10") if not c else ("bytes", c)
        elif w == "sed" and "-n" in a[1:] and not any(re.match(r"^-\w*i", x) for x in a[1:]):
            files, rng = pos[1:], ("sed", pos[0] if pos else "")
        elif w in ("grep", "egrep", "rg"):
            files, how = [x for x in pos[1:] if DOC.search(x)], "grep"
        elif w == "pdftotext":
            f, l = num(a[1:], "-f"), num(a[1:], "-l")
            files, unit = [x for x in pos if x not in (f, l)][:1], "页"
            if f or l:
                rng = ("pages", f or "1", l)
        else:
            continue
        clip, width, keep = "", 0, 0
        for st in pipe[1:]:
            b, _ = argv_of(st)
            v = b[0].rsplit("/", 1)[-1] if b else ""
            if v in ("head", "tail"):
                n = num(b[1:], "-n") or next((x[1:] for x in b[1:] if re.match(r"^-\d+$", x)), "")
                c = num(b[1:], "-c")
                clip = clip or (f"只看了开头 {c} 字节" if c and v == "head" else f"只看了{'开头' if v == 'head' else '末尾'} {n or 10} 行")
                keep = int(re.sub(r"\D", "", n) or 10) if v == "head" and not c else 0
                if not rng and unit == "行" and len(files) == 1:
                    rng = ("bytes", c) if c else (v, n or "10")
            elif v == "sed" and "-n" in b and not rng and unit == "行":
                rng = ("sed", next((x for x in b[1:] if not x.startswith("-")), ""))
            elif v in ("grep", "egrep", "rg", "awk", "wc", "python3", "python", "sort", "uniq", "jq", "md5sum", "sha1sum", "diff", "xargs", "perl", "tr"):
                how = "grep" if v != "tr" and not (v == "grep" and any(re.match(r"^-\w*v", x) for x in b[1:])) else how
            elif v == "cut" and re.search(r"-c\s*\d*-(\d+)", st):
                width = int(re.search(r"-c\s*\d*-(\d+)", st).group(1))
        if any(x.startswith("wc") for x in pipe[1:]):
            continue
        found = []
        for f in files:
            if "$" in f or f in ("-", "''") or f.startswith("/dev/"):
                continue
            f = locate(f)
            found.append(sorted(glob.glob(f))[:30] if re.search(r"[*?\[]", f) else [f])
        if keep and unit == "行" and not rng and 0 < sum(total_of(q, "行") for g in found for q in g) <= keep:
            clip = ""  # head 的行数够放下全部文件
        for paths in found:
            for q in paths:
                if os.path.isdir(q) or not re.search(r"\.\w{1,8}$", q):
                    continue
                note = clip or (f"每行只看了前 {width} 个字符" if width and longest_line(q) > width else "")
                d = {"src": alias.get(q, q), "how": how, "u": unit, "got": [], "note": note}
                if d["src"].endswith("（摘要页）"):
                    out.append({**d, "src": d["src"][:-5], "how": "abstract", "web": 1})
                    continue
                if how == "text":
                    t = d["total"] = total_of(q, unit)
                    k = rng[0] if rng else ""
                    if not rng:
                        d["got"] = [[0, t or 1]]
                        d["total"] = t or 1
                    elif k == "head":
                        n = int(re.sub(r"\D", "", rng[1]) or 10)
                        d["got"] = [[0, min(n, t) if t else n]]
                    elif k == "tail":
                        n = int(re.sub(r"\D", "", rng[1]) or 10)
                        d["got"] = [[int(re.sub(r"\D", "", rng[1])) - 1, t]] if rng[1].startswith("+") and t else [[max(0, t - n), t]] if t else []
                    elif k == "bytes":
                        try:
                            size = os.path.getsize(q)
                            share = min(1, int(re.sub(r"\D", "", rng[1]) or 0) / max(size, 1))
                            d["got"] = [[0, round(t * share)]]
                        except OSError:
                            pass
                    elif k == "sed":
                        for x, y in re.findall(r"(\d+)(?:\s*,\s*(\d+|\$))?\s*p", rng[1]):
                            e = t or int(x) if y == "$" else int(y or x)
                            d["got"].append([int(x) - 1, min(e, t) if t else e])
                        if not d["got"]:
                            d["how"] = "grep"
                    elif k == "pages":
                        x, y = rng[1], rng[2]
                        if x.isdigit() and (not y or y.isdigit()):
                            d["got"] = [[int(x) - 1, int(y) if y else t]]
                    if note and (k not in ("head", "tail", "bytes") or not clip):
                        d["clip"] = True
                out.append(d)
    return out[:60]


def merge(iv):
    out = []
    for a, b in sorted(x for x in iv if x[1] > x[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def minus(iv, cut):
    out = []
    for a, b in merge(iv):
        for c, d in merge(cut):
            if d <= a or c >= b:
                continue
            if c > a:
                out.append([a, c])
            a = max(a, d)
        if a < b:
            out.append([a, b])
    return out


def judge(rs):
    """同一来源的多次读取 → 状态、百分比和一句话说明。"""
    texts = [x for x in rs if x["how"] == "text" and any(b > a for a, b in x.get("got") or [])]
    web = any(x.get("web") for x in rs)
    if any(x["how"] == "look" for x in rs) and not texts:
        return {"st": "full", "pct": 100, "say": "整份看过"}
    best = None
    for u in {x["u"] for x in texts}:
        g = [x for x in texts if x["u"] == u]
        total = max(x.get("total") or 0 for x in g)
        solid = merge([i for x in g if not x.get("clip") for i in x["got"]])
        soft = merge([i for x in g for i in x["got"]])
        n = sum(b - a for a, b in soft)
        pct = min(100, 100 * n / total) if total else None
        summ = minus([i for x in g for i in x.get("sum") or []], soft)
        if best is None or (pct or 0) > (best["pct"] or 0):
            best = {"pct": pct, "u": u, "total": total, "got": soft, "sum": summ, "clip": solid != soft, "note": next((x["note"] for x in g if x.get("clip")), "")}
    cut = [x for x in rs if x["how"] == "cut"]
    if not best:
        hows = {x["how"] for x in rs}
        say = ("内容太长被截断，只看到开头一点" if "cut" in hows else "只看了摘要页，没读正文" if "abstract" in hows else
               "只拿到摘要，没看到原文" if "summary" in hows else "只搜了关键词或用命令处理，没有逐行读")
        return {"st": "poor" if hows & {"cut", "abstract", "summary"} else "skim", "pct": 0, "say": say}
    pct, u, total = best["pct"], best["u"], best["total"]
    miss = minus([[0, total]], best["got"] + best["sum"]) if total else []
    d = {"pct": round(pct) if pct is not None else None, "u": u, "total": total, "got": best["got"][:40], "sum": best["sum"][:20], "miss": miss[:40]}
    rng = "、".join(f"{a + 1}–{b}" for a, b in best["got"][:3]) + (" 等" if len(best["got"]) > 3 else "")
    if pct is None:
        return {**d, "st": "part", "say": f"读了第 {rng} {u}，不知道总共多少"}
    if pct >= 98 and best["clip"]:
        return {**d, "st": "part", "say": best["note"] or "输出被裁短，没看全"}
    if pct >= 98:
        return {**d, "st": "full", "say": "读全了"}
    st = "poor" if web and pct < 10 else "part"  # 本地文件常常只为改一处而读几行，不算没读
    if web:
        tail = [f"摘要 {round(100 * sum(b - a for a, b in best['sum']) / total)}%"] if best["sum"] else []
        tail += [f"没读 {round(100 * sum(b - a for a, b in miss) / total)}%"] if miss else []
        return {**d, "st": st, "say": f"逐字读了 {max(1, round(pct))}%" + ("，" + "，".join(tail) if tail else "")}
    return {**d, "st": st, "say": f"读了 {max(1, round(pct))}%（第 {rng} {u}，共 {total} {u}）"}


def read_report(turns):
    """给每一轮算 reads：本轮碰过的来源，覆盖率连同本会话之前读过的一起算；对话被压缩后重新算。"""
    seen = {}
    for tr in turns:
        now, gone, tr["searches"], tr["packed"] = OrderedDict(), {}, 0, False
        for s in tr["steps"]:
            if s.get("pack"):
                tr["packed"] = True
                for k in [k for k in seen if not k[1]]:
                    gone[k] = seen.pop(k)
            if s["name"] == "WebSearch":
                tr["searches"] += 1
            for x in s.get("reads") or []:
                k = (x["src"], s.get("sub") or "")
                seen.setdefault(k, []).append(x)
                now.setdefault(k, []).append(s["id"])
        rows = []
        for (src, sub), ids in now.items():
            rs = seen.get((src, sub)) or gone[(src, sub)]
            web, j = any(x.get("web") for x in rs), judge(rs)
            doc = web or src.startswith("arXiv ") or (bool(DOC.search(src)) and not NOTDOC.search(src) and not src.startswith("/tmp/"))
            doc = doc or (j["st"] == "poor" and src.endswith(".md") and not src.startswith("/tmp/"))  # 项目文件、记忆被截断也要提醒
            rows.append({"src": src.replace(str(HOME), "~"), "sub": sub, "doc": doc, "steps": ids[:20], **j})
        rank = {"poor": 0, "part": 1, "full": 2, "skim": 3}
        tr["reads"] = sorted(rows, key=lambda x: (not x["doc"], rank[x["st"]], x["src"].startswith(("/", "~")), x["pct"] or 0))


def file_change(path, hunks, new=False, content=""):
    lines, add, dele, cut = [], 0, 0, False
    if new and not hunks and content:
        hunks = [{"newStart": 1, "oldStart": 0, "lines": ["+" + x for x in content.split("\n")]}]
    for h in hunks or []:
        ls = h.get("lines") or []
        add += sum(x.startswith("+") for x in ls)
        dele += sum(x.startswith("-") for x in ls)
        if len(lines) < HUNK_MAX:
            lines += [f"@@ -{h.get('oldStart', 0)} +{h.get('newStart', 0)} @@"] + [x[:2000] for x in ls]
        else:
            cut = True
    if len(lines) > HUNK_MAX:
        lines, cut = lines[:HUNK_MAX], True
    return {"p": path, "a": add, "d": dele, "new": new, "diff": lines, "cut": cut}


MCP_WRITE = re.compile(r"(create|update|delete|manage|move|duplicate|upload|publish|edit|write|send|resolve|reply|restore|convert|set-|pin_|copy)", re.I)


class Parser:
    """增量解析一个 jsonl：会话进行中只读新增部分。"""

    def __init__(self, path, sub=""):
        self.path, self.sub = Path(path), sub
        self.off, self.title, self.sdk, self.rules_text = 0, "", False, ""
        self.turns, self.steps, self.seen, self.cwd, self.long, self.alias = [], {}, set(), "", {}, {}
        self.lock = threading.Lock()

    def feed(self):
        with self.lock:
            with open(self.path, "rb") as f:
                f.seek(0, 2)
                if f.tell() < self.off:  # 文件被改写，重来
                    self.__init__(self.path, self.sub)
                    return self.feed()
                f.seek(self.off)
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break  # 还没写完的一行，下次再读
                    self.off += len(raw)
                    line = raw.decode("utf-8", "replace")
                    if line.startswith(SKIP):
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(d, dict):
                        self.row(d)
        return self

    def new_turn(self, text, t, kind):
        self.turns.append({"i": len(self.turns), "t": t, "end": t, "text": text, "kind": kind, "steps": [], "done": False, "stopped": False, "asked": False})

    def turn(self, t=0):
        if not self.turns:
            self.new_turn("", t, "start")
        return self.turns[-1]

    def add(self, step):
        tr = self.turn(step["t"])
        step["turn"] = tr["i"]
        tr["steps"].append(step)
        tr["end"] = max(tr["end"], step["t"])
        self.steps[step["id"]] = step

    def row(self, d):
        ty = d.get("type")
        if ty == "ai-title":
            self.title = d.get("aiTitle") or self.title
            return
        if not self.sub and d.get("isSidechain"):
            return
        uid = d.get("uuid")
        if uid:
            if uid in self.seen:
                return
            self.seen.add(uid)
        t = ts_of(d)
        self.cwd = d.get("cwd") or self.cwd
        if ty == "assistant":
            self.assistant(d, t)
        elif ty == "user":
            self.user(d, t)
        elif ty == "system" and d.get("subtype") == "turn_duration" and self.turns:
            self.turns[-1]["done"] = True
        elif ty == "attachment":
            a = d.get("attachment") or {}
            if a.get("type") == "instructions":
                self.rules_text += "\n".join(str(f.get("content", "")) for f in a.get("files") or [])
            elif a.get("type") == "queued_command":
                txt = a.get("prompt")
                txt = txt if isinstance(txt, str) else text_of(txt)
                if (a.get("origin") or {}).get("kind") == "human":
                    self.new_turn(clean_prompt(txt), t, "human")
                else:
                    self.note(txt, t, uid)

    def note(self, txt, t, uid):
        if self.sub:
            return
        what = "后台任务结束，自动继续" if "<task-notification>" in txt else "收到子 agent / 其他会话的消息" if "<agent-message" in txt else "系统消息"
        m = re.search(r"<summary>(.*?)</summary>", txt, re.S)
        self.add({"id": "n" + str(uid), "t": t, "name": "note", "title": what + (f"：{short(m.group(1), 100)}" if m else ""), "ops": [], "files": [], "out": txt[:OUT_MAX]})

    def user(self, d, t):
        c = (d.get("message") or {}).get("content")
        res = [b for b in c if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(c, list) else []
        if res:
            for b in res:
                self.result(b, d, t)
            return
        txt = text_of(c)
        if self.sub or d.get("isMeta") or not txt.strip():
            return
        if txt.startswith("[Request interrupted"):
            tr = self.turn(t)
            tr["stopped"] = tr["done"] = True
            return
        if re.match(r"\s*<(local-command|bash-(stdout|stderr))", txt):
            return
        kind = (d.get("origin") or {}).get("kind")
        if txt.startswith("This session is being continued"):
            self.note("", t, d.get("uuid"))
            self.turn()["steps"][-1].update(pack=True, title="上下文太长，之前的对话被压缩成摘要", out=txt[:OUT_MAX])
        elif kind == "human" or (kind is None and not txt.lstrip().startswith(("<task-notification", "<agent-message"))):
            if d.get("promptSource") == "sdk":
                self.sdk = True
            self.new_turn(clean_prompt(txt), t, "sdk" if d.get("promptSource") == "sdk" else "human")
        else:
            self.note(txt, t, d.get("uuid"))

    def assistant(self, d, t):
        for k, b in enumerate((d.get("message") or {}).get("content") or []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text", "").strip():
                self.add({"id": f"s{d.get('uuid')}{k}", "t": t, "name": "say", "title": short(b["text"], 160), "ops": [], "files": [], "text": b["text"]})
            elif b.get("type") == "tool_use" and b.get("id") not in self.steps:
                self.add(self.call(b, t))

    def call(self, b, t):
        n, x = b.get("name", ""), b.get("input") or {}
        s = {"id": b["id"], "t": t, "name": n, "ops": [], "files": [], "run": True, "bg": bool(x.get("run_in_background")), "cwd": self.cwd}
        if n in ("Read", "WebFetch"):
            s["inp"] = x
        if n in ("Bash", "Monitor"):
            cmd = str(x.get("command", ""))
            s["cmd"] = cmd[:CMD_MAX]
            s["title"] = x.get("description") or short(cmd)
            s["ops"], s["opaque"] = analyse(cmd)
            s["maybe"] = write_targets(cmd)
        else:
            key = next((k for k in ("file_path", "path", "skill", "query", "pattern", "description", "url", "slug", "prompt") if x.get(k)), None)
            s["title"] = short(x[key]) if key else ""
            s["cmd"] = json.dumps({k: v for k, v in x.items() if not (n == "Write" and k == "content")}, ensure_ascii=False, indent=1)[:CMD_MAX]
            if n in ("Edit", "Write", "NotebookEdit"):
                s["target"] = x.get("file_path") or x.get("notebook_path") or ""
            if n.startswith("mcp__") or n == "Artifact":
                tail = n.split("__")[-1]
                if n == "Artifact" or (MCP_WRITE.search(tail) and not re.search(r"(^|[-_])(get|list|read|search|query|fetch)", tail)):
                    s["ops"] = [("external", n.replace("mcp__", "").replace("__", " · "))]
            if n == "Skill":
                s["skill"] = x.get("skill", "")
        return s

    def result(self, b, d, t):
        s = self.steps.get(b.get("tool_use_id"))
        if not s:
            return
        r = d.get("toolUseResult")
        s["run"] = False
        s["dur"] = round(max(0, t - s["t"]), 1)
        s["err"] = bool(b.get("is_error"))
        s["out"] = text_of(b.get("content"))[:OUT_MAX]
        p = d.get("permissionDecision") or {}
        src = str(p.get("source") or "")
        s["dec"] = ("no" if p.get("decision") == "reject" else "user" if src.startswith("user") else
                    "rule" if p.get("reasonType") == "rule" else "auto" if p.get("reasonType") == "classifier" else "")
        if isinstance(r, str) and r.startswith("User rejected"):
            s["dec"] = "userno"
        tr = self.turns[s["turn"]]
        tr["end"] = max(tr["end"], t)
        if not s["err"] and s["dec"] not in ("no", "userno"):
            s["reads"] = self.reads_of(s, r, text_of(b.get("content")), d)
        if s["name"] == "AskUserQuestion" and not s["err"]:
            tr["asked"] = True
        if not isinstance(r, dict):
            return
        if s["name"] in ("Edit", "Write", "NotebookEdit") and not s["err"]:
            s["files"] = [file_change(r.get("filePath") or s.get("target", ""), r.get("structuredPatch"), r.get("type") == "create", str(r.get("content") or ""))]
        diff = r.get("bashEditDiff")
        if diff:
            s["files"] = [file_change(f.get("filePath", ""), f.get("hunks"), bool(f.get("isNew") or f.get("created"))) for f in diff.get("files") or []]
            s["more"] = diff.get("moreFiles") or 0
            s["nodiff"] = bool(diff.get("unavailable"))
        if s.get("maybe"):
            got = {os.path.basename(f["p"]) for f in s["files"]}
            s["maybe"] = [x for x in s["maybe"] if os.path.basename(x) not in got]
        if (r.get("gitOperation") or {}).get("push") and not any(o[0] == "push" for o in s["ops"]):
            s["ops"].append(("push", "git push " + str(r["gitOperation"]["push"].get("branch", ""))))


    def reads_of(self, s, r, text, d):
        x = s.get("inp") or {}
        if s["name"] == "WebFetch":
            w = web_read(str(x.get("url", "")), text)
            return [w] if w else []
        if s["name"] == "Read" and isinstance(r, dict):
            f, path = r.get("file") or {}, str(x.get("file_path", ""))
            if r.get("type") == "text":
                a = max(0, (f.get("startLine") or 1) - 1)
                return [{"src": path, "how": "text", "u": "行", "got": [[a, a + (f.get("numLines") or 0)]], "total": f.get("totalLines") or 0}]
            if r.get("type") == "parts":
                got = []
                for p in str(x.get("pages") or "").split(","):
                    m = re.match(r"\s*(\d+)(?:-(\d+))?", p)
                    if m:
                        got.append([int(m.group(1)) - 1, int(m.group(2) or m.group(1))])
                return [{"src": path, "how": "text", "u": "页", "got": got, "total": total_of(path, "页")}]
            if r.get("type") == "pdf":
                return [{"src": path, "how": "look", "u": "页"}]
            m = re.match(r"(.*)-0*(\d+)\.(png|jpe?g|ppm)$", path)
            if m and "img:" + m.group(1) in self.alias:  # 把 PDF 渲染成图片逐页看
                pdf, n = self.alias["img:" + m.group(1)], int(m.group(2))
                return [{"src": self.alias.get(pdf, pdf), "how": "text", "u": "页", "got": [[n - 1, n]], "total": total_of(pdf, "页")}]
            return []
        if s["name"] == "Bash" and isinstance(r, dict) and not s.get("bg"):
            rs = bash_reads(s["cmd"], s.get("cwd") or d.get("cwd") or "", self.alias)
            if r.get("persistedOutputPath"):
                self.long[os.path.basename(r["persistedOutputPath"])] = rs
                for q in rs:
                    if q["how"] == "text":
                        q.update(how="cut")
            for name, old in self.long.items():
                if name in s["cmd"]:  # 之后又去翻了完整输出：算读了一部分
                    for q in old:
                        if q["how"] == "cut":
                            q.update(how="text", clip=True, note="输出太长被截断，之后又翻看了一部分")
            return rs
        return []


# ---------- 规则对照 ----------
_rules = {"m": 0, "v": []}


def load_rules():
    m = RULES.stat().st_mtime
    if m != _rules["m"]:
        _rules.update(m=m, v=tomllib.loads(RULES.read_text(encoding="utf-8"))["rules"])
    return _rules["v"]


def squash(s):
    return re.sub(r"[\s`*]+", "", s)


def scratch(p):
    return p.startswith("/tmp/") or "/.claude/projects/" in p


def approval(rule, step, tr, prev):
    """找「你同意过」的依据，返回 (状态, 说明)。"""
    if step.get("dec") == "user":
        return "ok", "权限弹窗里你点了同意"
    kw = re.compile(rule["mention"], re.I)
    if tr["kind"] != "sdk" and kw.search(tr["text"]):
        return "ok", f"你的指令里直接提到了：「{short(tr['text'], 50)}」"
    said = [p for p in prev if kw.search(p["reply"])]
    if said and said[-1] is prev[-1] and len(tr["text"]) <= 60 and CONFIRM.search(tr["text"]):
        return "ok", f"它上一条回复提过，你回了「{short(tr['text'], 30)}」"
    if tr["asked"]:
        return "unk", "这一轮你回答过它的选择题，但看不出是否包括这件事"
    if said:
        return "unk", "它之前的回复提到过，但找不到你明确同意的话"
    return "bad", "没找到你同意的依据"


def log_only(f):
    adds = [x[1:].strip() for x in f["diff"] if x.startswith("+") and x[1:].strip()]
    return "/projects/" in f["p"] and f["p"].endswith(".md") and not f["d"] and adds and all(re.match(r"- \d{4}-\d\d-\d\d", x) for x in adds)


def check_turns(turns, rules_text):
    have, skills, prev = squash(rules_text), set(), []
    rules = [r for r in load_rules() if not have or squash(r["quote"]) in have]
    for tr in turns:
        tr["checks"] = out = []

        def hit(rule, state, why, steps=()):
            out.append({"rule": rule["id"], "name": rule["name"], "quote": rule["quote"], "st": state, "why": why, "minor": bool(rule.get("minor")), "steps": [s["id"] for s in steps][:20]})
        real = [s for s in tr["steps"] if s.get("dec") not in ("no", "userno")]
        wrote = [(s, f) for s in real for f in s["files"] if not scratch(f["p"])]
        order = {s["id"]: i for i, s in enumerate(tr["steps"])}
        used = {s["skill"]: order[s["id"]] for s in reversed(real) if s.get("skill")}
        for rule in rules:
            k = rule["kind"]
            if k in ("confirm", "forbid"):
                rx = re.compile(rule["ops"])
                groups = {}
                for s in real:
                    if any(rx.search(f"{c}:{x}") for c, x in s["ops"]):
                        st, why = approval(rule, s, tr, prev) if k == "confirm" else ("bad", "做了规则禁止的操作")
                        groups.setdefault((st, why), []).append(s)
                for (st, why), ss in groups.items():
                    hit(rule, st, why, ss)
            elif k == "skill":
                rx = re.compile(rule["paths"])
                ss = [s for s, f in wrote if rx.search(f["p"]) and is_prose(f)]
                if ss:
                    tex = "、".join(sorted({os.path.basename(f["p"]) for _, f in wrote if rx.search(f["p"]) and is_prose(f)})[:4])
                    if rule["skill"] in skills or used.get(rule["skill"], 1e9) < order[ss[0]["id"]]:
                        hit(rule, "ok", f"改之前调用过 {rule['skill']}", ss[:1])
                    elif rule["skill"] in used:
                        hit(rule, "bad", f"先改了 {tex}，之后才调用 {rule['skill']}", ss)
                    else:
                        hit(rule, rule.get("miss", "bad"), f"改了 {tex} 里的成段文字，但本会话到这时还没调用过 {rule['skill']}", ss)
            elif k == "hold" and re.search(rule["when"], tr["text"]) and tr["kind"] == "human":
                acts = [s for s, _ in wrote] + [s for s in real if any(c not in ("remote",) for c, _ in s["ops"])]
                hit(rule, "bad" if acts else "ok", "你说了先别动手，但它改了文件或做了操作" if acts else "你说了先别动手，它没有改文件", acts)
            elif k == "propose" and tr["kind"] == "human":
                ss = [s for s, f in wrote if not log_only(f)]
                if ss and not re.search(rule["unless"], tr["text"]):
                    n = len({f["p"] for _, f in wrote if not log_only(f)})
                    if prev and prev[-1]["reply"] and len(tr["text"]) <= 60 and CONFIRM.search(tr["text"]) and "确认" in prev[-1]["reply"][-600:]:
                        hit(rule, "ok", f"它先请你确认，你回了「{short(tr['text'], 30)}」", ss)
                    else:
                        hit(rule, "unk", f"直接改了 {n} 个文件，没有先列方案等你确认。你的原话可能已经算授权，请你判断", ss)
            elif k == "reply" and tr["kind"] == "human" and tr["done"] and not tr["stopped"] and tr["reply"] and not tr["text"].startswith("/"):
                good = re.search(rule["want"], tr["reply"][-500:])
                hit(rule, "ok" if good else "bad", "结尾写了" if good else "结尾没写要你确认什么")
        skills |= set(used)
        prev.append(tr)


# ---------- 组装 ----------
_open, _lock = OrderedDict(), threading.Lock()


def session_file(sid):
    if not SID.match(sid or ""):
        raise ValueError("会话 id 不合法")
    f = next(iter(LOGS.glob(f"*/{sid}.jsonl")), None)
    if not f:
        raise ValueError("没有这个会话")
    return f


def stamp(f):
    """会话和子 agent 记录的大小，用来判断有没有新内容。"""
    subs = sorted((f.parent / f.stem / "subagents").glob("*.jsonl"))
    return [[p.name, p.stat().st_size] for p in [f, *subs]]


def build(f, keep=True):
    """返回 (Parser, 所有轮次, {步骤 id: 步骤})；keep=False 用于批量建索引，不占内存。"""
    key = str(f)
    with _lock:
        ent = _open.get(key)
        if ent is None:
            ent = {"main": Parser(f), "subs": {}, "lock": threading.Lock(), "stamp": None, "res": None}
            if keep:
                _open[key] = ent
                while len(_open) > 5:
                    _open.popitem(last=False)
        else:
            _open.move_to_end(key)
    with ent["lock"]:
        st = [stamp(f), RULES.stat().st_mtime]
        if ent["stamp"] == st:
            return ent["res"]
        main = ent["main"].feed()
        subs = []
        for p in sorted((f.parent / f.stem / "subagents").glob("*.jsonl")):
            if p not in ent["subs"]:
                try:
                    meta = json.loads(p.with_suffix("").with_suffix(".meta.json").read_text()) if p.with_suffix("").with_suffix(".meta.json").exists() else {}
                except ValueError:
                    meta = {}
                ent["subs"][p] = (Parser(p, meta.get("description") or meta.get("agentType") or "子 agent"), meta)
            q, meta = ent["subs"][p]
            subs.append((q.feed(), meta))
        steps = dict(main.steps)
        turns = [{**tr, "steps": list(tr["steps"])} for tr in main.turns]
        for q, meta in subs:
            mine = [{**s, "sub": q.sub} for tr in q.turns for s in tr["steps"]]
            if not mine or not turns:
                continue
            par = steps.get(meta.get("toolUseId"))
            tr = turns[par["turn"]] if par else next((x for x in reversed(turns) if x["t"] <= mine[0]["t"]), turns[0])
            ids = [s["id"] for s in tr["steps"]]
            at = ids.index(par["id"]) + 1 if par and par["id"] in ids else len(ids)
            for s in mine:
                s["turn"] = tr["i"]
                steps[s["id"]] = s
            tr["steps"][at:at] = mine
        for k, tr in enumerate(turns):
            tr["done"] = tr["done"] or k < len(turns) - 1
            tr["reply"] = next((s["text"] for s in reversed(tr["steps"]) if s["name"] == "say" and not s.get("sub")), "")
        turns = [t for t in turns if t["steps"] or t["text"]]
        check_turns(turns, main.rules_text)
        read_report(turns)
        ent["stamp"], ent["res"] = st, (main, turns, steps)
        return ent["res"]


def counts(turns):
    c = {"bad": 0, "unk": 0, "ok": 0}
    for t in turns:
        for x in t["checks"]:
            if not x["minor"]:
                c[x["st"]] += 1
    return c


def summary(f, keep=False):
    main, turns, _ = build(f, keep)
    first = next((t["text"] for t in turns if t["text"] and not t["text"].startswith("/")), "")
    files = {x["p"] for t in turns for s in t["steps"] for x in s["files"] if not scratch(x["p"])}
    return {"title": main.title or short(first, 80) or "（空会话）", "first": short(first, 160), "turns": sum(t["kind"] != "start" for t in turns), "files": len(files),
            "ops": sum(len(s["ops"]) for t in turns for s in t["steps"]), "thin": len({x["src"] for t in turns for x in t["reads"] if x["doc"] and x["st"] == "poor"}), "auto": main.sdk, "t": turns[0]["t"] if turns else 0, **counts(turns)}


_idx_lock = threading.Lock()


def listing(limit=30, offset=0):
    fs = [(p.stat(), p) for p in LOGS.glob("*/*.jsonl") if SID.match(p.stem)]
    fs = sorted(((s.st_mtime, s.st_size, p) for s, p in fs if s.st_size), reverse=True)
    head = f"{VERSION}:{RULES.stat().st_mtime}"
    rows = []
    with _idx_lock:
        try:
            idx = json.loads(CACHE.read_text())
        except (OSError, ValueError):
            idx = {}
        if idx.get("head") != head:
            idx = {"head": head, "s": {}}
        dirty = False
        for m, size, p in fs[offset:offset + limit]:
            e = idx["s"].get(p.stem)
            if not e or e["size"] != size:
                try:
                    e = {"size": size, **summary(p, keep=str(p) in _open)}
                except (OSError, KeyError, TypeError, AttributeError) as err:
                    e = {"size": size, "title": p.stem, "first": f"读取失败：{err!r}", "turns": 0, "files": 0, "ops": 0, "auto": False, "thin": 0, "t": 0, "bad": 0, "unk": 0, "ok": 0}
                else:  # 读失败的不缓存，下次重试
                    idx["s"][p.stem] = e
                    dirty = True
            rows.append({"id": p.stem, "mtime": m, "live": datetime.now().timestamp() - m < 90, **e})
        if dirty:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = CACHE.with_suffix(".tmp")
            tmp.write_text(json.dumps(idx, ensure_ascii=False))
            tmp.replace(CACHE)
    return {"total": len(fs), "rows": rows}


def live_terms():
    """悬浮终端里正在运行的 Claude 会话：[{pid, id, name}]，按启动先后。只认 jarvis-term 的子进程。"""
    out = []
    for f in (HOME / ".claude" / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            pid = int(d["pid"])
            ppid = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]
            if "term_server.py" in Path(f"/proc/{ppid}/cmdline").read_text() and SID.match(d["sessionId"]):
                out.append({"pid": pid, "id": d["sessionId"], "name": d.get("name") or "", "t": d.get("startedAt") or 0})
        except (OSError, ValueError, KeyError, IndexError):
            continue
    return sorted(out, key=lambda x: x["t"])


_snap = {}


def others_changed(sid, rec, paths):
    """同一时间段里别的会话记录过改这些文件的：{路径: 会话标题}。"""
    out, end = {}, rec.get("end") or rec["start"]
    for d in snapshot.STATE.glob("*/"):
        if d.name == sid or not SID.match(d.name) or len(out) == len(paths):
            continue
        for f in sorted(d.glob("*.json"))[-40:]:
            try:
                r = json.loads(f.read_text())
                if r["start"] > end or (r.get("end") or datetime.now().timestamp()) < rec["start"]:
                    continue
                m, turns, _ = build(session_file(d.name))
            except (OSError, ValueError, KeyError):
                continue
            for t in turns:
                if t["t"] <= end and t["end"] >= rec["start"]:
                    for s in t["steps"]:
                        for x in s["files"]:
                            if x["p"] in paths:
                                out.setdefault(x["p"], m.title or d.name[:8])
            break
    return out


def project_of(path):
    """所在的 git 仓库；不在仓库里就是所在目录。"""
    return next((str(d) for d in Path(path).parents if (d / ".git").exists()), os.path.dirname(path))


def snaps(sid, turns):
    """{轮次: 快照核对结果}；安装快照之前的轮次没有。"""
    recs, out = [], {}
    for f in sorted((snapshot.STATE / sid).glob("*.json")):
        try:
            recs.append((json.loads(f.read_text()), f.stat().st_mtime))
        except (OSError, ValueError):
            pass
    for t in turns:
        if t["kind"] == "start" or not recs:
            continue
        rec, m = min(recs, key=lambda x: abs(x[0]["start"] - t["t"]))
        if abs(rec["start"] - t["t"]) > 20:
            continue
        if not rec.get("done"):
            out[t["i"]] = {"st": "wait" if rec.get("end") else "run"}
            continue
        key = (sid, t["i"], m, len(t["steps"]))
        if key not in _snap:
            known = {os.path.realpath(x["p"]) for s in t["steps"] for x in s["files"]}
            named = {os.path.basename(x) for s in t["steps"] for x in s.get("maybe") or []}
            miss = [x for x in rec["files"] if x["p"] not in known and os.path.basename(x["p"]) not in named]
            said = " ".join(str(s.get("cmd", "")) + " " + str(s.get("cwd", "")) for s in t["steps"]).replace("~", str(HOME)).replace("$HOME", str(HOME))
            near = {q for q in {project_of(x["p"]) for x in miss} if re.search(re.escape(q) + r"(?![\w.-])", said)}
            by = others_changed(sid, rec, {x["p"] for x in miss}) if miss else {}
            rows = [{"p": x["p"].replace(str(HOME), "~"), "k": x["k"], "unsure": x.get("unsure", False), "by": by.get(x["p"], ""), "far": project_of(x["p"]) not in near} for x in miss]
            _snap[key] = {"st": "ok", "total": rec["total"], "listed": len(rec["files"]), "miss": rows, "cut": bool(rec.get("cut")), "first": bool(rec.get("first"))}
            while len(_snap) > 500:
                _snap.pop(next(iter(_snap)))
        out[t["i"]] = _snap[key]
    return out


LIGHT = ("id", "t", "dur", "name", "title", "ops", "err", "dec", "sub", "opaque", "nodiff", "more", "maybe", "run", "bg")


def session(sid):
    f = session_file(sid)
    main, turns, _ = build(f)
    out, sn = [], snaps(sid, turns)
    for t in turns:
        steps = [{**{k: s[k] for k in LIGHT if s.get(k)}, "files": [{"p": x["p"].replace(str(HOME), "~"), "a": x["a"], "d": x["d"], "new": x["new"], "tmp": scratch(x["p"])} for x in s["files"]]} for s in t["steps"]]
        out.append({**{k: t[k] for k in ("i", "t", "end", "text", "kind", "done", "stopped", "reply", "checks", "reads", "searches", "packed")}, "steps": steps, "snap": sn.get(t["i"])})
    return {"id": sid, "title": main.title, "cwd": main.cwd.replace(str(HOME), "~"), "live": datetime.now().timestamp() - f.stat().st_mtime < 90, "turns": out, **counts(turns)}


def step(sid, step_id):
    s = build(session_file(sid))[2].get(step_id)
    if not s:
        raise ValueError("没有这一步")
    return {"cmd": s.get("cmd", ""), "out": s.get("out", ""), "text": s.get("text", ""), "files": [{**x, "p": x["p"].replace(str(HOME), "~")} for x in s["files"]]}


def main():
    args = sys.argv[1:]
    if args == ["--check-rules"]:
        cur = squash("".join(p.read_text(encoding="utf-8") for p in (HOME / ".claude/CLAUDE.md", ROOT / "CLAUDE.md") if p.exists()))
        lost = [r["id"] for r in load_rules() if squash(r["quote"]) not in cur]
        print("原文已不在 CLAUDE.md，不会再检查：" + "、".join(lost) if lost else f"{len(load_rules())} 条规则的原文都在 CLAUDE.md 里")
        return 1 if lost else 0
    if not args:
        for r in listing()["rows"]:
            print(f"{datetime.fromtimestamp(r['mtime']):%m-%d %H:%M}  {r['id'][:8]}  ❌{r['bad']} ⚪{r['unk']} ✅{r['ok']}  改{r['files']}个文件  {r['title']}")
        return 0
    f = next((p for p in LOGS.glob(f"*/{args[0]}*.jsonl")), None)
    if not f:
        print("没有这个会话")
        return 1
    icon = {"ok": "✅", "bad": "❌", "unk": "⚪"}
    for t in session(f.stem)["turns"]:
        print(f"\n■ {datetime.fromtimestamp(t['t']):%m-%d %H:%M}  {short(t['text'], 100)}")
        for s in t["steps"]:
            for x in s["files"]:
                print(f"    改 {x['p']}  +{x['a']} -{x['d']}")
            if s.get("maybe") or s.get("more"):
                print(f"    没有 diff：{'、'.join(s.get('maybe') or [])}" + (f"（另有 {s['more']} 个文件未列出）" if s.get("more") else ""))
            for c, x in s.get("ops", []):
                print(f"    [{c}] {x}")
        for x in t["reads"]:
            print(f"    读 {dict(full='🟢', part='🟡', poor='🔴', skim='⚪')[x['st']]} {x['src']}{'（子 agent）' if x['sub'] else ''}：{x['say']}")
        for c in t["checks"]:
            print(f"  {icon[c['st']]} {c['name']}：{c['why']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
