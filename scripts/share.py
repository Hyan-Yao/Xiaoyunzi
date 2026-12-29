#!/usr/bin/env python3
"""公开分享页面：把家目录里的某个 HTML（或整个结果目录）变成一个免登录的只读链接。

与工作台完全分开：独立进程（默认 127.0.0.1:8791），公网入口（Tailscale Funnel、反向代理等）只指向这个端口，不要指向工作台。
服务端只会返回登记过的文件，没有终端、没有目录列表、不能写。链接 id 随机不可猜，长期有效，撤销靠 rm。

用法：
  python3 scripts/share.py add <文件.html>                    # 只分享这一个文件
  python3 scripts/share.py add <目录> [--entry index.html]    # 分享整个目录（HTML 引用的图片/CSS 一起可见）
  python3 scripts/share.py add <路径> --note "给 X 看的"       # 备注，只在 list 里显示
  python3 scripts/share.py add <文件> --dl                    # 链接带 ?dl=1：点开直接下载（任何链接都可以手动加）
  python3 scripts/share.py list                               # 列出所有分享
  python3 scripts/share.py alias <id> <短名>                  # 加短链接 /<短名>-<5 位随机>，再运行一次会换新的
  python3 scripts/share.py rm <id>                            # 撤销
  python3 scripts/share.py serve [--port 8791]                # 服务端（systemd 用户服务 jarvis-share）

支持 Range（视频可拖进度条、iOS 可播），?dl=1 强制下载。登记清单在 logs/share/<id>.json（不进 git）。每次请求都重新校验：路径必须在登记的文件/目录内
（解析符号链接后）、仍然存在、不含隐藏文件或目录（.git、.secrets 等一律 404）。
"""
import argparse
import functools
import gzip
import hashlib
import json
import mimetypes
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

HOME = Path.home().resolve()
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from config import CFG  # noqa: E402

SHARE_DIR = ROOT / "logs" / "share"
BASE_URL = CFG["share"]["url"].rstrip("/") or f"http://localhost:{CFG['share']['port']}"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
ALIAS_RE = re.compile(r"^/([a-z0-9]{1,20}-[a-z0-9]{5})/?$")  # 短链接，见 set_alias
# 绝不允许分享的位置（即使在家目录内）
FORBIDDEN = [HOME / ".ssh", HOME / ".config", HOME / ".local", ROOT / ".secrets", ROOT / ".git"]


def _hidden(path, base):
    """base 之下的相对部分是否含隐藏文件/目录。"""
    try:
        rel = path.relative_to(base)
    except ValueError:
        return True
    return any(p.startswith(".") for p in rel.parts)


def _allowed_root(path):
    if path == HOME or HOME not in path.parents:
        return False
    if _hidden(path, HOME):
        return False
    return not any(path == f or f in path.parents for f in FORBIDDEN)


def create(path, entry=None, note=""):
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"不存在：{path}")
    if not _allowed_root(p):
        raise ValueError(f"不允许分享这个位置（必须在家目录内，不能是家目录本身、隐藏目录或敏感目录）：{p}")
    if p.is_dir():
        if entry is None:
            htmls = sorted(f.name for f in p.glob("*.html"))
            entry = "index.html" if "index.html" in htmls else (htmls[0] if len(htmls) == 1 else None)
            if entry is None:
                raise ValueError("文件夹里没有 index.html 且 HTML 不止一个（或没有 HTML），请指定入口文件（--entry / 网页上的「入口 HTML」）")
        e = (p / entry).resolve()
        if not e.is_file() or p not in e.parents or _hidden(e, p):
            raise ValueError(f"入口文件无效：{entry}")
        entry = str(e.relative_to(p))
    else:
        entry = p.name
    SHARE_DIR.mkdir(parents=True, exist_ok=True)
    sid = secrets.token_urlsafe(16)
    rec = {"path": str(p), "dir": p.is_dir(), "entry": entry, "note": note, "created": int(time.time())}
    (SHARE_DIR / f"{sid}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return sid, rec


def url_for(sid, rec):
    return f"{BASE_URL}/s/{sid}/{quote(rec['entry'])}"


def listing():
    """所有分享（新的在前），供 CLI list 和工作台「分享」视图用。"""
    SHARE_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in SHARE_DIR.glob("*.json"):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": f.stem, "path": rec["path"], "dir": rec["dir"], "entry": rec["entry"],
                    "note": rec.get("note", ""), "created": rec["created"],
                    "url": url_for(f.stem, rec), "short": f"{BASE_URL}/{rec['alias']}" if rec.get("alias") else "", "ok": lookup(f.stem) is not None})
    return sorted(out, key=lambda r: -r["created"])


def remove(sid):
    f = SHARE_DIR / f"{sid}.json"
    if not ID_RE.match(sid) or not f.exists():
        raise ValueError(f"没有这个分享：{sid}")
    f.unlink()


def set_note(sid, note):
    f = SHARE_DIR / f"{sid}.json"
    if not ID_RE.match(sid) or not f.exists():
        raise ValueError(f"没有这个分享：{sid}")
    rec = json.loads(f.read_text(encoding="utf-8"))
    rec["note"] = " ".join(str(note).split())
    f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")


def set_alias(sid, name):
    """给分享加短路径 /<name>-<5 位随机>，跳转到完整链接。随机后缀防止被猜到；再次运行会换新的，旧短链失效。"""
    f = SHARE_DIR / f"{sid}.json"
    if not ID_RE.match(sid) or not f.exists():
        raise ValueError(f"没有这个分享：{sid}")
    if not re.fullmatch(r"[a-z0-9]{1,20}", name):
        raise ValueError("短名只能用 1–20 位小写字母和数字")
    alias = name + "-" + "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(5))
    rec = json.loads(f.read_text(encoding="utf-8"))
    rec["alias"] = alias
    f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"{BASE_URL}/{alias}"


def by_alias(alias):
    """短路径 → 分享 id；没有则 None。"""
    for f in SHARE_DIR.glob("*.json"):
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("alias") == alias:
                return f.stem
        except (OSError, ValueError):
            continue
    return None


def lookup(sid):
    if not ID_RE.match(sid):
        return None
    try:
        rec = json.loads((SHARE_DIR / f"{sid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    p = Path(rec.get("path", "")).resolve()
    if not p.exists() or not _allowed_root(p):
        return None
    rec["path"] = p
    return rec


def resolve(rec, rel):
    """登记项 + URL 内相对路径 → 允许返回的文件，否则 None。"""
    base = rec["path"]
    if not rec["dir"]:
        return base if rel == base.name and base.is_file() else None
    if not rel or rel.endswith("/"):
        rel = rel + "index.html"
    f = (base / rel).resolve()
    if base not in f.parents or _hidden(f, base) or not f.is_file():
        return None
    return f


GZIP_TYPES = re.compile(r"text/|application/(json|javascript|xml)|image/svg")
GZIP_MAX = 20 << 20  # 更大的文件不进内存，直接流式发送


@functools.lru_cache(maxsize=32)
def _packed(path, mtime_ns, size):
    """(内容哈希, gzip 后的字节)；文件改动后 mtime/size 变化，自动重算。"""
    data = Path(path).read_bytes()
    return hashlib.sha1(data).hexdigest()[:20], gzip.compress(data, 6, mtime=0)


def _accepts_gzip(header):
    for part in (header or "").split(","):
        name, _, q = part.partition(";")
        if name.strip().lower() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(\.0*)?\s*", q)
    return False


def _tags(header):
    return {t.strip().removeprefix("W/") for t in (header or "").split(",")}


class Handler(BaseHTTPRequestHandler):
    server_version = "share"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._common(extra)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _common(self, extra=None):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Cache-Control", "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        short = ALIAS_RE.match(path)
        if short:  # /<短名> → 完整链接
            sid = by_alias(short.group(1))
            rec = lookup(sid) if sid else None
            if rec is None:
                return self._send(404, b"Not found\n")
            return self._send(302, extra={"Location": f"/s/{sid}/{quote(rec['entry'])}"})
        m = re.match(r"^/s/([^/]+)(/(.*))?$", path)
        if path == "/robots.txt":
            return self._send(200, b"User-agent: *\nDisallow: /\n")
        rec = lookup(m.group(1)) if m else None
        if rec is None:
            return self._send(404, b"Not found\n")
        if m.group(2) is None:  # /s/<id> → 入口
            return self._send(302, extra={"Location": f"/s/{m.group(1)}/{quote(rec['entry'])}"})
        f = resolve(rec, m.group(3))
        if f is None:
            return self._send(404, b"Not found\n")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        st = f.stat()
        size = st.st_size
        # 省隧道流量：文本类 gzip；所有文件带 ETag，浏览器再次请求时内容没变回 304
        packed = None
        etag = f'"{st.st_mtime_ns:x}-{size:x}"'
        vary = {}
        if GZIP_TYPES.match(ctype) and 1024 < size <= GZIP_MAX:
            vary = {"Vary": "Accept-Encoding"}
            digest, gz = _packed(str(f), st.st_mtime_ns, size)
            etag = f'"{digest}"'
            if _accepts_gzip(self.headers.get("Accept-Encoding")) and not self.headers.get("Range") and len(gz) < size:
                packed, etag = gz, f'"{digest}-gz"'
        seen = _tags(self.headers.get("If-None-Match"))
        if etag in seen or "*" in seen:
            self.send_response(304)
            self._common({"ETag": etag, **vary})
            return self.end_headers()
        start, end, code = 0, size - 1, 200
        rng = re.match(r"^bytes=(\d*)-(\d*)$", self.headers.get("Range", "").strip())
        if self.headers.get("If-Range", etag) != etag:  # 续传时文件已变：发完整内容
            rng = None
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                start = int(rng.group(1))
                end = min(int(rng.group(2)), size - 1) if rng.group(2) else size - 1
            else:  # bytes=-N：最后 N 字节
                start = max(size - int(rng.group(2)), 0)
            if start > end or start >= size:
                return self._send(416, extra={"Content-Range": f"bytes */{size}"})
            code = 206
        extra = {"Accept-Ranges": "bytes", "ETag": etag, **vary}
        if code == 206:
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        if parse_qs(urlsplit(self.path).query).get("dl", ["0"])[0] not in ("", "0"):
            extra["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(f.name)}"
        if packed is not None:
            return self._send(200, packed, ctype, {**extra, "Content-Encoding": "gzip"})
        length = end - start + 1 if size else 0
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self._common(extra)
        self.end_headers()
        if self.command != "HEAD" and length:
            with f.open("rb") as fh:
                fh.seek(start)
                left = length
                try:
                    while left > 0:
                        buf = fh.read(min(1 << 16, left))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        left -= len(buf)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    do_HEAD = do_GET

    def _deny(self):
        self._send(405, b"Method not allowed\n")

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _deny


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("path")
    a.add_argument("--entry", help="目录分享时的入口文件（相对目录）")
    a.add_argument("--note", default="")
    a.add_argument("--dl", action="store_true", help="链接带 ?dl=1，点开直接下载而不是在浏览器里打开")
    sub.add_parser("list")
    r = sub.add_parser("rm")
    r.add_argument("ids", nargs="+")
    al = sub.add_parser("alias")
    al.add_argument("id")
    al.add_argument("name")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=CFG["share"]["port"])
    args = ap.parse_args()

    if args.cmd == "serve":
        mimetypes.add_type("text/javascript", ".mjs")
        ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
    elif args.cmd == "add":
        try:
            sid, rec = create(args.path, args.entry, args.note)
        except (OSError, ValueError) as e:
            print(f"失败：{e}", file=sys.stderr)
            return 1
        print(url_for(sid, rec) + ("?dl=1" if args.dl else ""))
        print(f"{'目录' if rec['dir'] else '文件'} {rec['path']} · 撤销：python3 scripts/share.py rm {sid}", file=sys.stderr)
    elif args.cmd == "alias":
        try:
            print(set_alias(args.id, args.name))
        except ValueError as e:
            print(f"失败：{e}", file=sys.stderr)
            return 1
    elif args.cmd == "list":
        for r in listing()[::-1]:
            ok = "" if r["ok"] else "  ⚠ 路径已失效"
            print(f"{r['id']}  {time.strftime('%Y-%m-%d', time.localtime(r['created']))}  {r['path']}"
                  f"{'/' if r['dir'] else ''}  {r['note']}{ok}\n    {r['url']}" + (f"\n    短链 {r['short']}" if r["short"] else ""))
    elif args.cmd == "rm":
        for sid in args.ids:
            try:
                remove(sid)
                print(f"已撤销 {sid}")
            except ValueError as e:
                print(e, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
