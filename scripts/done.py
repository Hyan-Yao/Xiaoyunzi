#!/usr/bin/env python3
"""本周已完成：汇总一周内勾掉的里程碑/行动和写下的日志，按项目分组。

用法：
  python3 scripts/done.py               # 本周（周一至今天），Markdown
  python3 scripts/done.py --last-week   # 上周（周一至周日）
  python3 scripts/done.py --json        # JSON（工作台 / 邮件用）
  python3 scripts/done.py --date 2026-10-16   # 以指定日期为「今天」
  python3 scripts/done.py --summarize   # 用 headless Claude 精简成要点，存 logs/done/YYYY-MM-DD.json

--summarize 由早报（scripts/morning.py）每天调用一次：邮件和工作台首页都只显示这份摘要，
完整明细在工作台里折叠。摘要是唯一会写文件的模式（只写 logs/done/，不碰项目文件）。

「勾掉」= 现在是 [x]，但在本周一 0 点时的 git 版本里不是 [x]（或当时还没有这一条）。
基准版本取周一 0 点前最后一个提交；仓库比这更新时取第一个提交。
网页勾选和对话里的修改都会进 git，所以两种来源都算。只读，不修改任何文件。
"""
import argparse
import json
import re
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import ROOT, parse_date, parse_project, sort_key  # noqa: E402
from config import CFG  # noqa: E402

SUMMARY_DIR = ROOT / "logs" / "done"
CLAUDE = os.path.expanduser(CFG["assistant"]["claude"])
SUMMARY_PROMPT = """下面是我{label}（{start} ~ {end}）在各项目上勾掉的条目和写下的日志。
请精简成「主要做成了什么」，给自己快速扫一眼用：
- 只保留有实质意义的进展（交付、提交、完成的关键节点、重要决定），合并同类、去掉琐碎和重复的过程记录。
- 每个项目最多 2 条要点，每条不超过 30 个汉字；没有实质进展的项目直接省略。总共不超过 10 条。
- 不要编造原文没有的内容，保留关键数字、日期、名称。
只输出一行 JSON，不要任何其他文字或代码围栏，格式：
{{"projects": [{{"id": "项目id", "name": "项目名", "points": ["要点1", "要点2"]}}]}}

原始记录（JSON）：
{data}"""

LOG_DATE_RE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}\s*[：:]?\s*")


def git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def baseline_rev(start):
    rev = git("rev-list", "-1", f"--before={start} 00:00", "HEAD").strip()
    return rev or git("rev-list", "--max-parents=0", "HEAD").split("\n")[0].strip()


def item_texts(text):
    """项目文件里所有 checklist 条目 → {文本: 是否已勾}。"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\s*- \[([ xX])\]\s*(.+)$", line)
        if m:
            out[m.group(2).strip()] = m.group(1).lower() == "x"
    return out


def week_range(today, last_week=False):
    start = today - timedelta(days=today.weekday())
    if last_week:
        start -= timedelta(days=7)
        return start, start + timedelta(days=6)
    return start, today


def collect(today=None, last_week=False):
    today = today or date.today()
    start, end = week_range(today, last_week)
    # 上周：「现在」取下周一 0 点前的版本，避免把本周勾的算进去
    end_rev = baseline_rev(end + timedelta(days=1)) if last_week else None
    base = baseline_rev(start)
    files = sorted(f for f in (ROOT / "projects").glob("*.md") if not f.name.startswith("_"))
    projects = []
    for p in sorted((parse_project(f) for f in files), key=sort_key):
        f = ROOT / "projects" / p["file"]
        rel = f"projects/{f.name}"
        now_text = git("show", f"{end_rev}:{rel}") if end_rev else f.read_text(encoding="utf-8")
        if not now_text:
            continue
        before_text = git("show", f"{base}:{rel}") if base else ""
        before = item_texts(before_text)

        def is_new_done(t, checked):
            if not checked or before.get(t) or "❌" in t:  # ❌ = Canvas 锁定未交，不算完成
                return False
            # 本周才建的项目文件：自带日期早于本周的已勾条目是以前完成的，不算
            d = parse_date(t)
            return bool(before_text) or not d or d >= start

        done = [t for t, checked in item_texts(now_text).items() if is_new_done(t, checked)]
        # 日志：解析「## 日志」里日期落在本周的条目
        logs, in_log = [], False
        for line in now_text.splitlines():
            if line.startswith("## "):
                in_log = line[3:].strip() == "日志"
            elif in_log and line.strip().startswith("- "):
                item = line.strip()[2:]
                d = parse_date(item[:12])
                if d and start <= d <= end:
                    logs.append({"date": d.isoformat(), "text": LOG_DATE_RE.sub("", item)})
        if done or logs:
            projects.append({"id": f.stem, "name": p["name"], "done": done, "logs": logs})
    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "done_count": sum(len(p["done"]) for p in projects),
        "log_count": sum(len(p["logs"]) for p in projects),
        "projects": projects,
    }


def to_markdown(data):
    lines = [f"## 已完成（{data['start']} ~ {data['end']}）：勾掉 {data['done_count']} 项，"
             f"进展记录 {data['log_count']} 条，涉及 {len(data['projects'])} 个项目"]
    if not data["projects"]:
        lines.append("- （还没有记录）")
    for p in data["projects"]:
        lines.append(f"\n### {p['name']}")
        lines += [f"- ✅ {t}" for t in p["done"]]
        lines += [f"- {l['date'][5:]}：{l['text']}" for l in p["logs"]]
    return "\n".join(lines)


def summarize(data, label="本周"):
    """用 headless Claude（不给任何工具）把完成记录精简成要点，返回可存档的 dict。"""
    slim = [{"id": p["id"], "name": p["name"], "done": p["done"],
             "logs": [f"{l['date'][5:]} {l['text']}" for l in p["logs"]]} for p in data["projects"]]
    out = {"generated": datetime.now().strftime("%Y-%m-%d %H:%M"), "label": label,
           "start": data["start"], "end": data["end"], "done_count": data["done_count"],
           "log_count": data["log_count"], "project_count": len(data["projects"]), "projects": []}
    if not slim:
        return out
    prompt = SUMMARY_PROMPT.format(label=label, start=data["start"], end=data["end"],
                                   data=json.dumps(slim, ensure_ascii=False))
    r = subprocess.run([CLAUDE, "-p", prompt, "--tools", ""], cwd=ROOT,
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {r.stderr.strip()[-500:]}")
    m = re.search(r"\{.*\}", r.stdout, re.S)
    if not m:
        raise RuntimeError("claude 输出不是 JSON: " + r.stdout[:500])
    names = {p["id"]: p["name"] for p in data["projects"]}
    for p in json.loads(m.group(0)).get("projects", []):
        pts = [str(t).strip() for t in p.get("points", []) if str(t).strip()]
        if pts:
            out["projects"].append({"id": p.get("id", ""), "name": names.get(p.get("id"), p.get("name", "")),
                                    "points": pts})
    return out


def save_summary(summary, today):
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    (SUMMARY_DIR / f"{today}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")


def load_summary(today=None, max_age=7):
    """最近一份摘要（不超过 max_age 天），没有返回 None。"""
    today = today or date.today()
    for f in sorted(SUMMARY_DIR.glob("*.json"), reverse=True) if SUMMARY_DIR.exists() else []:
        try:
            d = date.fromisoformat(f.stem)
        except ValueError:
            continue
        if d <= today:
            if (today - d).days > max_age:
                return None
            try:
                return {**json.loads(f.read_text(encoding="utf-8")), "date": f.stem}
            except ValueError:
                continue
    return None


def summary_markdown(s):
    lines = [f"{s['label']}已完成（{s['start']} ~ {s['end']}）：勾掉 {s['done_count']} 项，"
             f"进展记录 {s['log_count']} 条，涉及 {s['project_count']} 个项目"]
    if not s["projects"]:
        lines.append(f"- {s['label']}还没有记录")
    for p in s["projects"]:
        lines.append(f"- {p['name']}：" + "；".join(p["points"]))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--last-week", action="store_true", help="上周一至上周日")
    ap.add_argument("--date", help="以该日期为今天（YYYY-MM-DD）")
    ap.add_argument("--summarize", action="store_true", help="LLM 精简成要点并存到 logs/done/")
    args = ap.parse_args()
    today = date.fromisoformat(args.date) if args.date else date.today()
    data = collect(today, args.last_week)
    if args.summarize:
        s = summarize(data, "上周" if args.last_week else "本周")
        save_summary(s, today)
        print(json.dumps(s, ensure_ascii=False, indent=1) if args.json else summary_markdown(s))
        return
    print(json.dumps(data, ensure_ascii=False, indent=1) if args.json else to_markdown(data))


if __name__ == "__main__":
    sys.exit(main())
