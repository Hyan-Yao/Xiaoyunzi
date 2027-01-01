#!/usr/bin/env python3
"""Jarvis 工作台服务：页面 + 编辑 API。

用法：
  python3 scripts/serve.py              # http://127.0.0.1:8765
  python3 scripts/serve.py --port 9000

只监听 127.0.0.1，没有自己的登录。远程访问请走只有你能进的私有网络，并把域名加进 config.toml 的 [web] allowed_hosts。
- 请求的 Host 必须是 localhost 或 allowed_hosts 里的域名，否则 403（防 DNS rebinding）。
- 终端、文件管理器、上传只在 [terminal] enabled = true 时提供；分享只在 [share] enabled = true 时提供。
- 所有 /api/* 请求必须带 `X-Jarvis: 1` 请求头（防 CSRF：跨站表单无法设置自定义头）。
- 网页上的每次编辑都会自动 git commit，可随时回滚。
- /p/<项目>：项目展示页；/p/<项目>/files/<路径>：只读提供该项目 `results:` 目录下的文件（白名单扩展名）。
- /api/upload?name=<文件名>[&dir=<相对 uploads 的目录>]：请求体就是文件原始字节（不是 multipart），流式写入
  uploads/YYYY-MM-DD/（或 dir），不限大小；上传文件夹时先 POST /api/upload/dir?name=<文件夹名> 分配一个不重名目录；
  uploads/ 不进 git。悬浮终端的 📎 / 拖拽 / 粘贴截图都走这里，上传完把路径填进当前对话。
- /api/fs/*：「文件」视图的文件管理器（家目录范围，见 filemgr.py）。
- /dl/<id>：下载链接（scripts/dl.py 生成，3 天过期）；单个文件直接下载，多个文件/文件夹现场打包成 zip。
  不需要 X-Jarvis 头（链接要能直接点开），id 是随机串。
- /api/share/*：「分享」视图，管理免登录公开分享链接（见 share.py；链接本身由独立服务 jarvis-share 提供，不经过这里）。
- /trace：「轨迹」页，每条指令对应的改动、重要操作和规则对照（只读，见 trace.py）；只在 [trace] enabled = true 时提供。
- /api/term：悬浮终端，WebSocket 连到 PTY 里的 Claude Code CLI（见 term.py），需页面内嵌的 token。
  会话由独立服务 jarvis-term（term_server.py，127.0.0.1:8766）托管，这里只做字节级转发，所以重启工作台不会结束会话。
  终端前端是 scripts/term_widget.{js,css}（/static/ 下提供），由 term_snippet() 注入主页、项目展示页和结果 HTML/MD 页。
"""
import argparse
import gzip
import hashlib
import html
import mimetypes
import http.server
import json
import re
import shutil
import socket
import struct
import sys
import threading
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dashboard import PROJECT_TEMPLATE, build_data, build_project, load_project, render_html, results_root  # noqa: E402
import dl  # noqa: E402
import filemgr  # noqa: E402
import config  # noqa: E402
from config import CFG  # noqa: E402

TERM_ON, SHARE_ON, TRACE_ON = (CFG[k]["enabled"] for k in ("terminal", "share", "trace"))
TERM_PORT = CFG["terminal"]["port"]
if TERM_ON:
    import term  # noqa: E402
    import cc_usage  # noqa: E402
    import codex_usage  # noqa: E402
    import tunnel_usage  # noqa: E402
if SHARE_ON:
    import share  # noqa: E402
if TRACE_ON:
    import trace as trail  # noqa: E402  （scripts/trace.py，不是标准库 trace）

ROOT = Path(__file__).resolve().parent.parent
EDITABLE = re.compile(r"^(inbox\.md|(projects|daily|weekly)/[A-Za-z0-9][A-Za-z0-9._-]*\.md)$")
META_KEYS = {"name", "status", "priority", "deadline", "weekly", "venue", "lead"}
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]"} | {h.lower() for h in CFG["web"]["allowed_hosts"]}
TERM_PATHS = ("/api/term", "/api/fs/", "/api/upload", "/api/cc-usage", "/api/codex-usage", "/api/tunnel-usage")
write_lock = threading.Lock()
# 项目展示页可直接打开的结果文件类型
RESULT_TYPES = {".html", ".htm", ".md", ".txt", ".log", ".csv", ".json", ".png", ".jpg", ".jpeg", ".svg", ".pdf"}
MD_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>:root{{--bg:#fff;--text:#37352f;--line:rgba(55,53,47,.15);--soft:#f7f7f5}}
@media (prefers-color-scheme: dark){{:root{{--bg:#191919;--text:rgba(255,255,255,.88);--line:rgba(255,255,255,.12);--soft:#202020}}}}
body{{background:var(--bg);color:var(--text);font:15px/1.6 ui-sans-serif,-apple-system,"Segoe UI","PingFang SC",sans-serif;max-width:1100px;margin:0 auto;padding:24px 16px 80px}}
table{{border-collapse:collapse;display:block;overflow-x:auto;font-size:13px}}th,td{{border:1px solid var(--line);padding:4px 8px;white-space:nowrap}}
pre,code{{background:var(--soft);border-radius:4px}}pre{{padding:12px;overflow-x:auto}}</style></head>
<body><div id="md"></div><textarea id="src" hidden>{src}</textarea>
<script src="https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js"></script>
<script>const s=document.getElementById("src").value;try{{document.getElementById("md").innerHTML=marked.parse(s)}}catch(e){{document.getElementById("md").innerHTML="<pre></pre>";document.querySelector("#md pre").textContent=s}}</script>
</body></html>"""


# 悬浮终端组件（/static/<名>），以及注入到各页面的片段
STATIC = {name: Path(__file__).resolve().parent / name for name in ("term_widget.js", "term_widget.css")}


def term_snippet(ctx=""):
    """注入悬浮 Claude Code 终端；ctx 是本页对应文件的 @路径（第一次打开时填进输入框）。"""
    if not TERM_ON:
        return ""
    # Claude Code 把会话存在 ~/.claude/projects/<路径，非字母数字换成 ->/
    hist = ".claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", str(ROOT))
    cfg = json.dumps({"token": term.TOKEN, "ctx": ctx, "home": str(Path.home()), "jarvis": str(ROOT), "hist": hist,
                      "traffic": CFG["traffic"]["enabled"], "trace": TRACE_ON}, ensure_ascii=False).replace("</", "<\\/")
    return (f'<link rel="stylesheet" href="/static/term_widget.css"><script>window.JARVIS_TERM = {cfg};</script>'
            '<script src="/static/term_widget.js"></script>')


def with_term(body, ctx=""):
    """在最后一个 </body> 前插入终端片段（没有就追加在末尾）；body 为 str。"""
    i = body.lower().rfind("</body>")
    snip = term_snippet(ctx)
    return body + snip if i < 0 else body[:i] + snip + body[i:]


def claude_path(path):
    """Claude Code 里引用文件的写法：仓库内用相对路径，仓库外用绝对路径。"""
    path = Path(path)
    return str(path.relative_to(ROOT)) if ROOT in path.parents else str(path)


UPLOADS = ROOT / "uploads"
upload_lock = threading.Lock()


def safe_part(name, default="file"):
    name = unicodedata.normalize("NFC", name)
    return re.sub(r"[^\w.\-]+", "_", name).strip("._")[:120] or default


def unique_path(parent, name, make_dir=False):
    """parent/name；重名时加 -1、-2…。先占位（空文件/空目录）防止并发上传撞名。"""
    stem, dot, ext = name.rpartition(".") if "." in name and not make_dir else (name, "", "")
    stem, ext = stem[:120], ext[:16]
    parent.mkdir(parents=True, exist_ok=True)
    with upload_lock:
        for i in range(10000):
            cand = parent / (f"{stem}{'-' + str(i) if i else ''}{dot}{ext}")
            if not cand.exists():
                cand.mkdir() if make_dir else cand.touch()
                return cand
    raise ValueError("重名文件过多")


def upload_dir(rel):
    """uploads/ 下的子目录（文件夹上传时由 /api/upload/dir 分配）；不能越出 uploads/。"""
    parts = [safe_part(x, "") for x in rel.replace("\\", "/").split("/")]
    d = UPLOADS.joinpath(*[x for x in parts if x]).resolve()
    if d == UPLOADS.resolve() or UPLOADS.resolve() not in d.parents:
        raise ValueError("目录不合法")
    return d


def upload_target(name, rel_dir=""):
    """uploads/今天/安全文件名；文件夹上传时为 uploads/<rel_dir>/安全文件名。"""
    name = safe_part(Path(name.replace("\\", "/")).name)
    return unique_path(upload_dir(rel_dir) if rel_dir else UPLOADS / date.today().isoformat(), name)


def sha(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def resolve(rel):
    if not rel or not EDITABLE.match(rel):
        raise ValueError(f"不允许编辑的路径：{rel}")
    path = (ROOT / rel).resolve()
    if ROOT not in path.parents:
        raise ValueError("路径越界")
    return path


def git_commit(rel, message):
    config.git_commit([rel], f"web: {message}")


def read_lines(path):
    text = path.read_text(encoding="utf-8")
    return text, text.splitlines()


def write_lines(path, lines):
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def section_bounds(lines, section):
    """返回 (标题行号, 段落结束行号[不含])；不存在则 (None, None)。"""
    start = next((i for i, l in enumerate(lines) if l.strip() == f"## {section}"), None)
    if start is None:
        return None, None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


# ---------- 编辑操作 ----------
def op_save(body):
    path = resolve(body["path"])
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    if body.get("base") is not None and body["base"] != sha(current):
        return 409, {"error": "文件已被其他地方修改，请刷新后重试", "content": current, "hash": sha(current)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body["content"].replace("\r\n", "\n"), encoding="utf-8")
    git_commit(body["path"], f"edit {body['path']}")
    return 200, {"ok": True}


def op_toggle(body):
    path = resolve(body["path"])
    _, lines = read_lines(path)
    i = int(body["line"])
    if not (0 <= i < len(lines)) or body.get("text", "") not in lines[i]:
        return 409, {"error": "该条目已变化，请刷新"}
    m = re.match(r"^(\s*- \[)([ xX])(\].*)$", lines[i])
    if not m:
        return 400, {"error": "不是复选框条目"}
    done = m.group(2) == " "
    lines[i] = m.group(1) + ("x" if done else " ") + m.group(3)
    write_lines(path, lines)
    git_commit(body["path"], f"{'check' if done else 'uncheck'} {body.get('text', '')[:40]}")
    return 200, {"ok": True}


def op_delete(body):
    """删除一个复选框条目（连同它缩进更深的子条目/续行）。"""
    path = resolve(body["path"])
    _, lines = read_lines(path)
    i = int(body["line"])
    if not (0 <= i < len(lines)) or body.get("text", "") not in lines[i]:
        return 409, {"error": "该条目已变化，请刷新"}
    if not re.match(r"^\s*- \[[ xX]\]", lines[i]):
        return 400, {"error": "不是复选框条目"}
    begin = next((j for j in range(i, -1, -1) if "canvas:begin" in lines[j] or "canvas:end" in lines[j]), None)
    if begin is not None and "canvas:begin" in lines[begin]:
        return 400, {"error": "Canvas 自动同步的条目不能删除（下次同步会恢复）"}
    indent = len(lines[i]) - len(lines[i].lstrip())
    end = i + 1
    while end < len(lines) and lines[end].strip() and len(lines[end]) - len(lines[end].lstrip()) > indent:
        end += 1
    del lines[i:end]
    write_lines(path, lines)
    git_commit(body["path"], f"delete {body.get('text', '')[:40]}")
    return 200, {"ok": True}


def op_append(body):
    path = resolve(body["path"])
    section, kind = body["section"], body.get("kind", "todo")
    text = " ".join(str(body["text"]).split())
    if not text:
        return 400, {"error": "内容为空"}
    item = {"todo": f"- [ ] {text}", "log": f"- {date.today().isoformat()}：{text}"}.get(kind, f"- {text}")
    _, lines = read_lines(path)
    start, end = section_bounds(lines, section)
    if start is None:
        lines += ["", f"## {section}", item]
    else:
        # 去掉占位条目，插在该段最后一个列表项之后
        keep = [l for l in lines[start + 1:end] if not ("待补充" in l and l.strip().startswith("- "))]
        last = max((j for j, l in enumerate(keep) if l.strip().startswith("- ")), default=-1)
        if last == -1:
            keep = [l for l in keep if l.strip()]  # 段内只有空行/说明时直接接在标题后
            keep = keep + [item, ""]
        else:
            keep.insert(last + 1, item)
        lines = lines[:start + 1] + keep + lines[end:]
    write_lines(path, lines)
    git_commit(body["path"], f"add to {section}: {text[:40]}")
    return 200, {"ok": True}


def op_meta(body):
    path = resolve(body["path"])
    key, value = body["key"], " ".join(str(body.get("value", "")).split())
    if key not in META_KEYS:
        return 400, {"error": f"不支持的字段：{key}"}
    _, lines = read_lines(path)
    if not lines or lines[0].strip() != "---":
        return 400, {"error": "文件没有 frontmatter"}
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return 400, {"error": "frontmatter 未闭合"}
    idx = next((i for i in range(1, end) if lines[i].split(":", 1)[0].strip() == key), None)
    if idx is None:
        lines.insert(end, f"{key}: {value}")
    else:
        lines[idx] = f"{key}: {value}"
    write_lines(path, lines)
    git_commit(body["path"], f"set {key}={value or '(空)'}")
    return 200, {"ok": True}


def op_new_project(body):
    slug = str(body.get("slug", "")).strip().lower()
    name = " ".join(str(body.get("name", "")).split())
    if not re.match(r"^[a-z0-9][a-z0-9-]*$", slug) or not name:
        return 400, {"error": "文件名只能用小写字母、数字和连字符，名称不能为空"}
    rel = f"projects/{slug}.md"
    path = resolve(rel)
    if path.exists():
        return 409, {"error": f"{rel} 已存在"}
    path.write_text(
        f"---\nname: {name}\nstatus: active\npriority:\ndeadline:\nweekly:\nvenue:\nlead:\n"
        f"collaborators: []\nnotion_url:\n---\n\n## 目标\n（待补充）\n\n## 里程碑\n- [ ] （待补充）\n\n"
        f"## 下一步行动\n- [ ] （待补充）\n\n## 等待他人\n\n## 日志\n"
        f"- {date.today().isoformat()}：在网页工作台新建\n", encoding="utf-8")
    git_commit(rel, f"new project {slug}")
    return 200, {"ok": True, "id": slug}


def op_inbox(body):
    text = " ".join(str(body.get("text", "")).split())
    if not text:
        return 400, {"error": "内容为空"}
    path = ROOT / "inbox.md"
    content = path.read_text(encoding="utf-8") if path.exists() else "# Inbox\n"
    path.write_text(content.rstrip("\n") + f"\n- [{date.today().isoformat()}] {text}\n", encoding="utf-8")
    git_commit("inbox.md", f"inbox: {text[:40]}")
    return 200, {"ok": True}


def op_share_add(body):
    raw = str(body.get("path", "")).strip()
    if not raw:
        return 400, {"error": "路径为空"}
    path = Path(raw).expanduser()
    if not path.is_absolute():  # 文件管理器传的是相对家目录的路径
        path = filemgr.HOME / path
    try:
        sid, rec = share.create(path, (body.get("entry") or "").strip() or None, " ".join(str(body.get("note", "")).split()))
    except (OSError, ValueError) as e:
        return 400, {"error": str(e).removeprefix("[Errno 2] ")}
    return 200, {"ok": True, "id": sid, "url": share.url_for(sid, rec)}


def op_share_rm(body):
    share.remove(str(body.get("id", "")))
    return 200, {"ok": True}


def op_share_note(body):
    share.set_note(str(body.get("id", "")), body.get("note", ""))
    return 200, {"ok": True}


def live_data():
    """工作台实时数据：项目数据 + 只在服务模式下才有的分享列表。"""
    return {**build_data(), "shares": share.listing() if SHARE_ON else []}


OPS = {"/api/save": op_save, "/api/toggle": op_toggle, "/api/delete": op_delete, "/api/append": op_append,
       "/api/meta": op_meta, "/api/new-project": op_new_project, "/api/inbox": op_inbox}
if SHARE_ON:
    OPS |= {"/api/share/add": op_share_add, "/api/share/rm": op_share_rm, "/api/share/note": op_share_note}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def reply(self, code, body, ctype, revalidate=False):
        """统一发送响应：客户端支持就 gzip；revalidate=True 时带 ETag，内容没变回 304（省隧道流量）。"""
        gz = (len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or "")
              and re.match(r"text/|application/(json|javascript|xml)|image/svg", ctype) is not None)
        etag = None
        if revalidate and code == 200 and self.command == "GET":
            etag = '"%s%s"' % (hashlib.sha1(body).hexdigest()[:20], "-gz" if gz else "")
            if etag in (self.headers.get("If-None-Match") or ""):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, no-cache")
                self.send_header("Vary", "Accept-Encoding")
                self.end_headers()
                return
        if gz:
            body = gzip.compress(body, 6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if etag:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, no-cache")
        else:
            self.send_header("Cache-Control", "no-store")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, code, obj):
        self.reply(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", revalidate=True)

    def api_guard(self):
        if self.headers.get("X-Jarvis") != "1":
            self.send_json(403, {"error": "缺少 X-Jarvis 请求头"})
            return False
        return True

    def send_body(self, body, ctype, revalidate=False):
        self.reply(200, body, ctype, revalidate)

    def project_page(self, pid, json_only=False):
        data = build_project(pid)
        if data is None:
            self.send_error(404, "没有这个项目")
            return
        if json_only:  # 展示页原地刷新用：只取数据，不整页重载（悬浮终端不受影响）
            self.send_json(200, data)
            return
        page = with_term(render_html(data, PROJECT_TEMPLATE), load_project(pid)[1])
        self.send_body(page.encode("utf-8"), "text/html; charset=utf-8")

    def result_file(self, pid, rel):
        """只读提供项目 results 目录下的文件；越界、隐藏文件或非白名单类型一律 404。"""
        p, _ = load_project(pid)
        root = results_root(p) if p else None
        rel = unquote(rel)
        path = (root / rel).resolve() if root and rel else None
        if (path is None or root not in path.parents or not path.is_file()
                or path.suffix.lower() not in RESULT_TYPES
                or any(part.startswith(".") for part in path.relative_to(root).parts)):
            self.send_error(404)
            return
        if path.suffix.lower() == ".md":
            src = html.escape(path.read_text(encoding="utf-8", errors="replace"), quote=False)
            body = with_term(MD_PAGE.format(title=html.escape(path.name), src=src), claude_path(path))
            self.send_body(body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path.suffix.lower() in (".html", ".htm"):
            page = with_term(path.read_bytes().decode("utf-8", errors="replace"), claude_path(path))
            self.send_body(page.encode("utf-8"), "text/html; charset=utf-8")
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() in (".txt", ".log", ".csv"):
            ctype = "text/plain"
        if ctype.startswith("text/") or ctype == "application/json":
            ctype += "; charset=utf-8"
        self.send_body(path.read_bytes(), ctype, revalidate=True)

    def download(self, did):
        entry = dl.lookup(did)
        if entry is None:
            self.send_error(404, "Link not found or expired")
            return
        paths, name = entry["paths"], entry["name"]
        single = len(paths) == 1 and paths[0].is_file()
        from urllib.parse import quote
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(name)[0] if single else None) or "application/zip")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if single:
            self.send_header("Content-Length", str(paths[0].stat().st_size))
        self.end_headers()  # zip 边打包边发，没有 Content-Length，HTTP/1.0 发完即关连接
        try:
            if single:
                with open(paths[0], "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 1 << 20)
            else:
                dl.write_zip(paths, self.wfile)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def allowed(self):
        """Host 白名单 + 未启用的功能一律 404。"""
        host = re.sub(r":\d+$", "", (self.headers.get("Host") or "").lower())
        if host not in ALLOWED_HOSTS:
            self.send_error(403, "Host not allowed", "Add this host to [web] allowed_hosts in config.toml")
            return False
        path = urlparse(self.path).path
        if (not TERM_ON and path.startswith(TERM_PATHS)) or (not TRACE_ON and path.startswith(("/trace", "/api/trace/"))):
            self.send_error(404)
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        url = urlparse(self.path)
        m = re.match(r"^/p/([^/]+)(?:/files/(.+))?/?$", url.path)
        if m and m.group(2):
            self.result_file(m.group(1), m.group(2))
        elif m:
            self.project_page(m.group(1), json_only="json" in parse_qs(url.query))
        elif url.path in ("/", "/dashboard.html"):
            extra = {"home_dir": str(filemgr.HOME), "jarvis_dir": str(ROOT)}
            if TERM_ON:
                extra |= {"term_token": term.TOKEN, "vscode_url": filemgr.vscode_url()}
            body = render_html({**live_data(), **extra})
            body = body.replace("<!--__TERM__-->", term_snippet(), 1).encode("utf-8")
            self.send_body(body, "text/html; charset=utf-8")
        elif url.path.startswith("/static/") and url.path[8:] in STATIC:
            name = url.path[8:]
            self.send_body(STATIC[name].read_bytes(), "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8", revalidate=True)
        elif url.path.startswith("/dl/"):
            self.download(url.path[4:])
        elif url.path == "/api/term":
            self.term_proxy()
        elif url.path == "/api/fs/raw":
            q = parse_qs(url.query)
            if q.get("token", [""])[0] != term.TOKEN:
                self.send_error(403)
                return
            try:
                filemgr.send_raw(self, q)
            except filemgr.ERRORS as e:
                self.send_error(404, str(e))
        elif url.path in filemgr.GETS:
            if self.api_guard():
                self.fs_reply(filemgr.GETS[url.path], {k: v[0] for k, v in parse_qs(url.query).items()})
        elif url.path == "/trace":
            page = (Path(__file__).resolve().parent / "trace_template.html").read_text(encoding="utf-8")
            page = page if "embed" in parse_qs(url.query) else with_term(page)  # 嵌在终端右侧栏里时不再套一层终端
            self.send_body(page.encode("utf-8"), "text/html; charset=utf-8")
        elif url.path.startswith("/api/trace/"):
            if self.api_guard():
                self.trace_api(url.path[11:], {k: v[0] for k, v in parse_qs(url.query).items()})
        elif url.path == "/api/cc-usage":
            if self.api_guard():
                self.send_json(200, cc_usage.get())
        elif url.path == "/api/codex-usage":
            if self.api_guard():
                self.send_json(200, codex_usage.get())
        elif url.path == "/api/tunnel-usage":
            if self.api_guard():
                self.send_json(200, tunnel_usage.get())
        elif url.path == "/api/data":
            if self.api_guard():
                self.send_json(200, live_data())
        elif url.path == "/api/file":
            if not self.api_guard():
                return
            try:
                rel = parse_qs(url.query).get("path", [""])[0]
                path = resolve(rel)
                text = path.read_text(encoding="utf-8") if path.exists() else ""
                self.send_json(200, {"path": rel, "content": text, "hash": sha(text)})
            except ValueError as e:
                self.send_json(400, {"error": str(e)})
        else:
            self.send_error(404)

    def trace_api(self, what, q):
        try:
            if what == "list":
                self.send_json(200, trail.listing(min(int(q.get("limit", 40)), 1000)))
            elif what == "session":
                self.send_json(200, trail.session(q.get("id", "")))
            elif what == "live":
                self.send_json(200, {"rows": trail.live_terms()})
            elif what == "step":
                self.send_json(200, trail.step(q.get("id", ""), q.get("step", "")))
            else:
                self.send_error(404)
        except (ValueError, OSError) as e:
            self.send_json(400, {"error": str(e)})

    def term_proxy(self):
        """把 /api/term 的 WebSocket 原样转发给 jarvis-term（term_server.py），两个方向各一个线程搬字节。"""
        try:
            up = socket.create_connection(("127.0.0.1", TERM_PORT), timeout=5)
        except OSError:
            self.send_error(502, "jarvis-term not running")
            return
        up.settimeout(None)
        self.close_connection = True
        head = self.requestline + "\r\n" + "".join(f"{k}: {v}\r\n" for k, v in self.headers.items()) + "\r\n"
        client = self.connection
        # 浏览器不再接收时别让转发线程永远卡在发送上（term.py 那边也有同样的超时）
        client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", 30, 0))

        def pump(read, dst):
            try:
                while True:
                    data = read(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            for sk in (up, client):
                try:
                    sk.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        try:
            up.sendall(head.encode("latin-1"))
        except OSError:
            up.close()
            return
        t = threading.Thread(target=pump, args=(up.recv, client), daemon=True)
        t.start()
        pump(self.rfile.read1, up)  # rfile 可能已缓冲了握手之后的字节，用 read1 取
        t.join(5)
        up.close()

    def fs_reply(self, fn, arg):
        try:
            code, obj = fn(arg)
        except FileNotFoundError as e:
            code, obj = 404, {"error": str(e)}
        except PermissionError as e:
            code, obj = 403, {"error": f"没有权限：{e.filename or e}"}
        except filemgr.ERRORS as e:
            code, obj = 400, {"error": str(e)}
        try:
            self.send_json(code, obj)
        except OSError:
            pass

    def upload(self, query):
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        if n < 0:
            self.send_json(411, {"error": "缺少 Content-Length"})
            return
        try:
            path = upload_target(query.get("name", ["file"])[0], query.get("dir", [""])[0])
        except (ValueError, OSError) as e:
            self.send_json(400, {"error": str(e)})
            return
        part = path.with_name(path.name + ".part")
        try:
            with open(part, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ConnectionError("上传中断")
                    f.write(chunk)
                    left -= len(chunk)
            part.replace(path)
        except (OSError, ConnectionError) as e:
            part.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            try:
                self.send_json(500, {"error": f"保存失败：{e}"})
            except OSError:
                pass
            return
        self.send_json(200, {"ok": True, "path": str(path.relative_to(ROOT)), "size": n})

    def do_POST(self):
        if not self.allowed() or not self.api_guard():
            return
        url = urlparse(self.path)
        if url.path == "/api/upload":
            self.upload(parse_qs(url.query))
            return
        if url.path == "/api/fs/upload":
            self.fs_reply(lambda q: filemgr.upload(self, q, unique_path, safe_part), parse_qs(url.query))
            return
        if url.path == "/api/upload/dir":
            try:
                d = unique_path(UPLOADS / date.today().isoformat(), safe_part(parse_qs(url.query).get("name", ["folder"])[0], "folder"), make_dir=True)
            except (ValueError, OSError) as e:
                self.send_json(400, {"error": str(e)})
                return
            self.send_json(200, {"ok": True, "dir": str(d.relative_to(UPLOADS)), "path": str(d.relative_to(ROOT))})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"error": "请求体不是合法 JSON"})
            return
        path = urlparse(self.path).path
        if path in OPS:
            try:
                with write_lock:
                    code, obj = OPS[path](body)
            except (ValueError, KeyError) as e:
                code, obj = 400, {"error": str(e)}
            self.send_json(code, obj)
        elif path in filemgr.OPS:
            with write_lock:
                self.fs_reply(filemgr.OPS[path], body)
        else:
            self.send_error(404)

    def log_message(self, *args):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CFG["web"]["port"])
    args = ap.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"Jarvis 工作台：http://localhost:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
