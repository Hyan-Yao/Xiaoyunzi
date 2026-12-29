#!/usr/bin/env python3
"""下载链接：把家目录里的文件/文件夹变成一个可点击的下载链接（config.toml 的 [web] urls 每个地址一个，内容相同）。

用法：
  python3 scripts/dl.py <路径> [<路径>…]           # 默认 3 天后过期
  python3 scripts/dl.py a.pdf b.pdf --name 报销材料  # 多个文件打成「报销材料.zip」
  python3 scripts/dl.py <路径> --hours 6            # 自定义有效期
  python3 scripts/dl.py --list                      # 列出未过期的链接

单个文件直接下载；多个文件或文件夹在下载时现场打包成 zip（跳过 .git、__pycache__）。
链接清单存在 logs/dl/<id>.json（不进 git），id 随机不可猜；服务端 /dl/<id> 每次都重新校验
过期时间和路径（只能是家目录内、仍然存在）。服务重启后链接照样有效。实现见 serve.py 的 /dl/。
"""
import argparse
import json
import re
import secrets
import sys
import time
import zipfile
from pathlib import Path

HOME = Path.home().resolve()
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from config import CFG  # noqa: E402

DL_DIR = ROOT / "logs" / "dl"
BASE_URLS = CFG["web"]["urls"] or [f"http://localhost:{CFG['web']['port']}"]
DEFAULT_HOURS = 72
SKIP_DIRS = {".git", "__pycache__"}
ID_RE = r"^[A-Za-z0-9_-]{16,64}$"


def in_home(path):
    return path == HOME or HOME in path.parents


def create(paths, hours=DEFAULT_HOURS, name=None):
    files = []
    for p in paths:
        path = Path(p).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f"不存在：{p}")
        if not in_home(path):
            raise ValueError(f"只能分享家目录内的文件：{p}")
        files.append(str(path))
    if len(files) == 1 and Path(files[0]).is_file():
        fname = Path(files[0]).name
    else:
        stem = name or (Path(files[0]).name if len(files) == 1 else f"jarvis-{time.strftime('%Y%m%d-%H%M')}")
        fname = stem if stem.endswith(".zip") else stem + ".zip"
    DL_DIR.mkdir(parents=True, exist_ok=True)
    purge()
    did = secrets.token_urlsafe(16)
    entry = {"paths": files, "name": fname, "created": int(time.time()),
             "expires": int(time.time() + hours * 3600)}
    (DL_DIR / f"{did}.json").write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
    return did, entry


def links(did):
    return "\n".join(f"{base.rstrip('/')}/dl/{did}" for base in BASE_URLS)


def purge():
    """删掉过期的链接清单。"""
    now = time.time()
    for f in DL_DIR.glob("*.json"):
        try:
            if json.loads(f.read_text(encoding="utf-8"))["expires"] < now:
                f.unlink()
        except (OSError, ValueError, KeyError):
            f.unlink(missing_ok=True)


def lookup(did):
    """id → 清单；不存在、过期、路径已越界或已删除时返回 None。"""
    if not re.match(ID_RE, did):
        return None
    try:
        entry = json.loads((DL_DIR / f"{did}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if entry.get("expires", 0) < time.time():
        return None
    paths = [Path(p).resolve() for p in entry.get("paths", [])]
    if not paths or not all(in_home(p) and p.exists() for p in paths):
        return None
    entry["paths"] = paths
    return entry


def iter_files(paths):
    """(绝对路径, zip 内路径)；文件夹保留顶层文件夹名。"""
    for p in paths:
        if p.is_file():
            yield p, p.name
            continue
        for f in sorted(p.rglob("*")):
            rel = f.relative_to(p.parent)
            if f.is_file() and not SKIP_DIRS.intersection(rel.parts):
                yield f, str(rel)


def write_zip(paths, out):
    """流式写 zip 到不可 seek 的输出（socket），zipfile 会自动用 data descriptor。"""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for f, arc in iter_files(paths):
            zf.write(f, arc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--hours", type=float, default=DEFAULT_HOURS, help="有效期（小时），默认 72")
    ap.add_argument("--name", help="打包时 zip 的文件名")
    ap.add_argument("--list", action="store_true", help="列出未过期的链接")
    args = ap.parse_args()
    if args.list:
        DL_DIR.mkdir(parents=True, exist_ok=True)
        purge()
        for f in sorted(DL_DIR.glob("*.json"), key=lambda f: f.stat().st_mtime):
            e = json.loads(f.read_text(encoding="utf-8"))
            print(f"{e['name']}  到期 {time.strftime('%m-%d %H:%M', time.localtime(e['expires']))}\n{links(f.stem)}")
        return 0
    if not args.paths:
        ap.error("需要至少一个路径")
    try:
        did, entry = create(args.paths, args.hours, args.name)
    except (OSError, ValueError) as e:
        print(f"失败：{e}", file=sys.stderr)
        return 1
    print(links(did))
    print(f"{entry['name']} · {time.strftime('%m-%d %H:%M', time.localtime(entry['expires']))} 前有效", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
