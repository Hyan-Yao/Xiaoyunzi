"""网页文件管理器的后端（工作台「文件」视图）：浏览 / 查看 / 编辑 / 新建 / 重命名 / 删除 / 上传 / 下载。

- 范围是整个家目录（HOME）；路径一律用相对 HOME 的形式传递，解析后越出 HOME 的拒绝（符号链接也按解析后的位置算）。
- 写文件带 base 哈希做冲突检测（和 /api/save 一样）；删除走回收站（gio trash），不直接 rm。
- 改动落在 Jarvis 仓库里时自动 git commit（提交信息以 `web:` 开头），仓库外的文件不管。
- 下载 / 预览图片用 GET /api/fs/raw?path=&token=（<img>/<a> 无法带自定义请求头，所以用页面里的 token 校验）。
"""
import hashlib
import json
import mimetypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

from config import git_commit

HOME = Path.home().resolve()
ROOT = Path(__file__).resolve().parent.parent  # Jarvis 仓库
MAX_TEXT = 5 * 1024 * 1024
TEXT_EXT = {".md", ".txt", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
            ".sh", ".bash", ".zsh", ".html", ".css", ".tex", ".bib", ".csv", ".tsv", ".log", ".xml", ".svg", ".c", ".h",
            ".cpp", ".hpp", ".java", ".go", ".rs", ".rb", ".r", ".sql", ".service", ".timer", ".conf", ".env", ".ipynb"}


def vscode_url():
    """VS Code 隧道（code-tunnel 用户服务）的网页地址，直接打开 Jarvis 目录；没配置隧道时返回空串。"""
    try:
        name = json.loads((HOME / ".vscode/cli/code_tunnel.json").read_text())["name"]
    except (OSError, ValueError, KeyError):
        return ""
    return f"https://vscode.dev/tunnel/{name}{ROOT}"


def resolve(rel, must_exist=True):
    """相对 HOME 的路径 → 绝对路径；越界抛 ValueError。"""
    rel = (rel or "").replace("\\", "/").strip("/")
    path = (HOME / rel).resolve() if rel else HOME
    if path != HOME and HOME not in path.parents:
        raise ValueError("路径越界（只能访问家目录）")
    if must_exist and not path.exists():
        raise FileNotFoundError(f"不存在：{rel or '~'}")
    return path


def rel_of(path):
    return str(path.relative_to(HOME)) if path != HOME else ""


def sha_bytes(b):
    return hashlib.sha1(b).hexdigest()


def maybe_commit(paths, message):
    """改动在 Jarvis 仓库内就提交（只提交这些路径；被 .gitignore 忽略的自然提交不上）。"""
    rels = [str(p.relative_to(ROOT)) for p in paths if p == ROOT or ROOT in p.parents]
    if not rels:
        return
    git_commit(rels, f"web: {message}")


def is_text(path, head):
    if b"\0" in head:
        return False
    if path.suffix.lower() in TEXT_EXT:
        return True
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        return e.start > len(head) - 4  # 只是截断在多字节字符中间


def op_list(q):
    path = resolve(q.get("path", ""))
    if not path.is_dir():
        raise NotADirectoryError("不是文件夹")
    out = []
    with os.scandir(path) as it:
        for e in it:
            try:
                st = e.stat()
                is_dir = e.is_dir()
            except OSError:  # 失效的符号链接等
                st, is_dir = None, False
            out.append({"name": e.name, "dir": is_dir, "link": e.is_symlink(),
                        "size": st.st_size if st and not is_dir else None, "mtime": int(st.st_mtime) if st else None})
    out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return 200, {"path": rel_of(path), "entries": out}


def op_read(q):
    path = resolve(q.get("path", ""))
    if path.is_dir():
        raise IsADirectoryError("是文件夹")
    size = path.stat().st_size
    mime = mimetypes.guess_type(path.name)[0] or ""
    with open(path, "rb") as f:
        head = f.read(8192)
    info = {"path": rel_of(path), "size": size, "mime": mime, "mtime": int(path.stat().st_mtime),
            "writable": os.access(path, os.W_OK)}
    if not is_text(path, head):
        return 200, {**info, "kind": "binary"}
    if size > MAX_TEXT:
        return 200, {**info, "kind": "large"}
    data = path.read_bytes()
    return 200, {**info, "kind": "text", "content": data.decode("utf-8", "replace"), "hash": sha_bytes(data)}


def op_write(body):
    path = resolve(body["path"], must_exist=False)
    if path.is_dir():
        raise IsADirectoryError("是文件夹")
    current = path.read_bytes() if path.exists() else b""
    if body.get("base") is not None and body["base"] != sha_bytes(current):
        return 409, {"error": "文件已在别处被修改（磁盘上的版本更新）", "hash": sha_bytes(current)}
    data = body["content"].encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.jarvis-tmp")
    tmp.write_bytes(data)
    if path.exists():
        shutil.copymode(path, tmp)
    tmp.replace(path)
    maybe_commit([path], f"edit {rel_of(path)}")
    return 200, {"ok": True, "hash": sha_bytes(data), "mtime": int(path.stat().st_mtime)}


def _new_target(body):
    name = str(body.get("name", "")).strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError("名称不合法")
    parent = resolve(body.get("dir", ""))
    if not parent.is_dir():
        raise NotADirectoryError("目标不是文件夹")
    target = parent / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"已存在：{name}")
    return target


def op_create(body):
    target = _new_target(body)
    if body.get("kind") == "dir":
        target.mkdir()
    else:
        target.touch()
        maybe_commit([target], f"new file {rel_of(target)}")
    return 200, {"ok": True, "path": rel_of(target)}


def op_rename(body):
    src = resolve(body["path"])
    if src == HOME:
        raise ValueError("不能重命名家目录")
    target = _new_target({"dir": rel_of(src.parent), "name": body["name"]})
    src.rename(target)
    maybe_commit([src, target], f"rename {rel_of(src)} -> {target.name}")
    return 200, {"ok": True, "path": rel_of(target)}


def op_trash(body):
    path = resolve(body["path"])
    if path == HOME:
        raise ValueError("不能删除家目录")
    if sys.platform == "darwin":  # macOS 14+ 自带 /usr/bin/trash
        cmd = ["trash", str(path)]
    else:
        cmd = ["gio", "trash", "--", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise OSError(f"移到回收站失败：{r.stderr.strip() or r.returncode}")
    maybe_commit([path], f"delete {rel_of(path)}")
    return 200, {"ok": True}


OPS = {"/api/fs/write": op_write, "/api/fs/create": op_create, "/api/fs/rename": op_rename, "/api/fs/trash": op_trash}
GETS = {"/api/fs/list": op_list, "/api/fs/read": op_read}
ERRORS = (ValueError, OSError, KeyError)


def upload(handler, q, unique_path, safe_part):
    """POST /api/fs/upload?dir=<目标文件夹>&name=<文件名>[&sub=<相对子目录>]：原始字节流式写入，重名自动加 -1。"""
    try:
        n = int(handler.headers.get("Content-Length") or -1)
    except ValueError:
        n = -1
    if n < 0:
        return 411, {"error": "缺少 Content-Length"}
    base = resolve(q.get("dir", [""])[0])
    if not base.is_dir():
        raise NotADirectoryError("目标不是文件夹")
    sub = [safe_part(x, "") for x in q.get("sub", [""])[0].split("/")]
    parent = base.joinpath(*[x for x in sub if x]).resolve()
    if parent != base and base not in parent.parents:
        raise ValueError("目录不合法")
    name = q.get("name", ["file"])[0].replace("\\", "/").rsplit("/", 1)[-1].strip() or "file"
    if name in (".", ".."):
        name = "file"
    path = unique_path(parent, name)
    part = path.with_name(path.name + ".part")
    try:
        with open(part, "wb") as f:
            left = n
            while left > 0:
                chunk = handler.rfile.read(min(left, 1 << 20))
                if not chunk:
                    raise ConnectionError("上传中断")
                f.write(chunk)
                left -= len(chunk)
        part.replace(path)
    except (OSError, ConnectionError):
        part.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        raise
    return 200, {"ok": True, "path": rel_of(path), "size": n}


def send_raw(handler, q):
    """流式发送文件（预览 / 下载）；dl=1 时作为附件下载。"""
    path = resolve(q.get("path", [""])[0])
    if not path.is_file():
        handler.send_error(404)
        return
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if ctype.startswith("text/") or path.suffix.lower() in TEXT_EXT and ctype in ("application/octet-stream", ""):
        ctype = "text/plain; charset=utf-8"
    if ctype in ("text/html", "image/svg+xml") and not q.get("dl"):
        ctype = "text/plain; charset=utf-8"  # 不在本站源下执行任意 HTML/SVG 脚本
    size = path.stat().st_size
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(size))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    if q.get("dl"):
        from urllib.parse import quote
        handler.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
    handler.end_headers()
    with open(path, "rb") as f:
        shutil.copyfileobj(f, handler.wfile, 1 << 20)
