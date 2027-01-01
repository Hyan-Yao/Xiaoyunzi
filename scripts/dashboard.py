#!/usr/bin/env python3
"""生成 Jarvis 可视化工作台：读取 projects/*.md 与 inbox.md，输出自包含的 dashboard.html。

用法：
  python3 scripts/dashboard.py           # 生成 dashboard.html
  python3 scripts/dashboard.py --open    # 生成并用浏览器打开

只读项目文件；dashboard.html 是生成物（已 gitignore），不要手改。
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import ROOT, analyze, parse_project, sort_key  # noqa: E402
import done  # noqa: E402
from config import CFG  # noqa: E402

HPC_ON = CFG["hpc"]["enabled"]
if HPC_ON:
    import hpc  # noqa: E402

TEMPLATE = Path(__file__).resolve().parent / "dashboard_template.html"
OUT = ROOT / "dashboard.html"
PROJECT_TEMPLATE = Path(__file__).resolve().parent / "project_template.html"
SUMMARY = "jarvis_summary.json"  # 实验仓库生成的结果摘要（见 jarvis skill）


def to_json(p):
    out = dict(p)
    out["deadline"] = p["deadline"].isoformat() if p["deadline"] else None
    out["last_log"] = p["last_log"].isoformat() if p["last_log"] else None
    out["weekly"] = [{"weekday": wd, "what": what} for wd, what in p["weekly"]]
    for key in ("milestones", "actions"):
        out[key] = [{**t, "date": t["date"].isoformat() if t["date"] else None} for t in p[key]]
    out["id"] = Path(p["file"]).stem
    return out


def today_plan(today):
    """读 daily/<今天>.md 中「## 计划…」小节的表格，返回 {title, head, rows}；没有则 None。"""
    f = ROOT / "daily" / f"{today.isoformat()}.md"
    if not f.exists():
        return None
    title, rows, on = None, [], False
    for line in f.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            on = line[3:].startswith("计划")
            if on:
                title = line[3:].strip()
            continue
        if on and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                rows.append(cells)
    if not rows:
        return None
    return {"title": title, "head": rows[0], "rows": rows[1:]}


def build_data():
    today = date.today()
    files = sorted(f for f in (ROOT / "projects").glob("*.md") if not f.name.startswith("_"))
    projects = sorted((parse_project(f) for f in files), key=sort_key)
    red, yellow, info = analyze(projects, today)

    inbox_path = ROOT / "inbox.md"
    inbox = [l[2:].strip() for l in inbox_path.read_text(encoding="utf-8").splitlines()
             if l.startswith("- ")] if inbox_path.exists() else []
    # 集群：只读 logs/hpc/ 快照，不连 SSH（快照由 hpc.py / jarvis-hpc.timer 刷新）
    clusters = hpc.annotate([hpc.load_cached(h) for h in hpc.HOSTS]) if HPC_ON else []
    hpc_warn = [(lvl, t) for c in clusters for lvl, t in hpc.summarize(c) if lvl != "info"]
    dailies = sorted(p.stem for p in (ROOT / "daily").glob("*.md")) if (ROOT / "daily").exists() else []

    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": today.isoformat(),
        "projects": [to_json(p) for p in projects],
        "warnings": [{"level": "red", "text": t} for t in red]
                    + [{"level": "yellow", "text": t} for t in yellow]
                    + [{"level": "info", "text": t} for t in info]
                    + [{"level": lvl, "text": "算力 · " + t} for lvl, t in hpc_warn],
        "inbox": inbox,
        "done": done.collect(today),
        "done_summary": done.load_summary(today),  # 早报每天生成一次的精简版
        "hpc": [{**c, "status": hpc.status_line(c)} for c in clusters],
        "dailies": dailies[-14:],
        "today_plan": today_plan(today),
        "root": str(ROOT),
        "app": {"name": CFG["assistant"]["name"], "user": CFG["assistant"]["user"],
                "hpc": HPC_ON, "share": CFG["share"]["enabled"], "terminal": CFG["terminal"]["enabled"], "trace": CFG["trace"]["enabled"]},
    }


def results_root(p):
    """项目 frontmatter `results:` 指向的实验目录（含 jarvis_summary.json），没有则 None。"""
    raw = p.get("results") or ""
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    return path if path.is_dir() else None


def load_project(pid):
    """/p/<pid> 对应的项目数据和源文件相对路径；不存在返回 (None, None)。"""
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", pid):
        return None, None
    f = ROOT / "projects" / f"{pid}.md"
    if f.exists() and not f.name.startswith("_"):
        return parse_project(f), f"projects/{pid}.md"
    return None, None


def build_project(pid):
    """单个项目展示页的数据；项目不存在返回 None。"""
    p, _ = load_project(pid)
    if p is None:
        return None
    red, yellow, _ = analyze([p], date.today())
    root = results_root(p)
    summary, error = None, None
    if root:
        try:
            summary = json.loads((root / SUMMARY).read_text(encoding="utf-8"))
        except FileNotFoundError:
            error = f"{root / SUMMARY} 不存在"
        except (OSError, ValueError) as e:
            error = f"读取 {SUMMARY} 失败：{e}"
    elif p.get("results"):
        error = f"results 目录不存在：{p['results']}"
    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": date.today().isoformat(),
        "project": to_json(p),
        "warnings": [{"level": "red", "text": t} for t in red] + [{"level": "yellow", "text": t} for t in yellow],
        "results_dir": str(root) if root else p.get("results", ""),
        "summary": summary,
        "summary_error": error,
    }


def render_html(data, template=TEMPLATE):
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return template.read_text(encoding="utf-8").replace("/*__DATA__*/null", payload)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--open", action="store_true", help="生成后用浏览器打开")
    args = ap.parse_args()

    OUT.write_text(render_html(build_data()), encoding="utf-8")
    print(f"已生成 {OUT}")

    if args.open:
        opener = "xdg-open" if sys.platform.startswith("linux") else "open"
        subprocess.Popen([opener, str(OUT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    sys.exit(main())
