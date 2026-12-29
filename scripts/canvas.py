#!/usr/bin/env python3
"""Jarvis Canvas 只读查询：本学期课程的作业截止、仍可补交的逾期作业、近期公告。

TA 课程不列作业，只看公告。

用法：
  python3 scripts/canvas.py                  # 默认：未来 14 天截止 + 可补交的逾期 + 近 3 天公告
  python3 scripts/canvas.py --days 7         # 截止窗口改为 7 天
  python3 scripts/canvas.py --term 2026Fall  # 指定学期（课程代码前缀），默认按今天推算
  python3 scripts/canvas.py --date 2026-10-20
  python3 scripts/canvas.py --sync           # 把本学期作业同步进 projects/coursework.md 的「里程碑」

只发 GET 请求，不向 Canvas 提交/修改任何内容（--sync 只写本地 projects/coursework.md 并 git commit 该文件）。学校地址和令牌文件在 config.toml 的 [canvas] 里配置（令牌：Canvas → Account → Settings → New Access Token）。
仅依赖标准库。时间统一换算为 [assistant] timezone。
"""
import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from config import CFG, git_commit, secret_path, tz  # noqa: E402

TOKEN_FILE = secret_path(CFG["canvas"]["token_file"])
COURSEWORK = ROOT / "projects" / "coursework.md"
SYNC_BEGIN = "<!-- canvas:begin 由 scripts/canvas.py --sync 自动生成；手改会被覆盖，勾选会保留 -->"
SYNC_END = "<!-- canvas:end -->"
BASE = CFG["canvas"]["url"].rstrip("/") + "/api/v1/"
TZ = tz()
WEEKDAY_CN = "一二三四五六日"


def get(path, params=None):
    """GET 并自动翻页（Link: rel="next"）。"""
    token = TOKEN_FILE.read_text().strip()
    url = BASE + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    out = []
    while url:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
            link = r.headers.get("Link", "")
        if not isinstance(data, list):
            return data
        out.extend(data)
        m = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = m.group(1) if m else None
    return out


def term_prefix(d):
    season = "Spring" if d.month <= 5 else "Summer" if d.month <= 7 else "Fall"
    return f"{d.year}{season}"


def to_local(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ) if s else None


def fmt(dt, today):
    days = (dt.date() - today).days
    rel = "今天" if days == 0 else "明天" if days == 1 else f"{days} 天后" if days > 0 else f"已过 {-days} 天"
    return f"{dt:%m-%d}（周{WEEKDAY_CN[dt.weekday()]}）{dt:%H:%M}，{rel}"


def short(course):
    m = re.match(r"(\w+ \d+)", course["name"])
    return m.group(1) if m else course["course_code"]


def is_ta(course):
    return bool({e["type"] for e in course.get("enrollments", [])} & {"ta", "teacher"})


def semester_courses(prefix):
    return [c for c in get("courses", {"enrollment_state": "active", "per_page": 50})
            if prefix in c.get("course_code", "")]


def assignments(courses):
    """学生课程中有截止日期、已发布的作业（TA 课程跳过）。"""
    out = []
    for c in courses:
        if is_ta(c):
            continue
        for a in get(f"courses/{c['id']}/assignments", {"per_page": 100, "include[]": ["submission"]}):
            due = to_local(a.get("due_at"))
            if not due or not a.get("published", True):
                continue
            sub = a.get("submission") or {}
            out.append({
                "due": due, "course": short(c), "name": a["name"], "points": a.get("points_possible"),
                "done": sub.get("workflow_state") in ("submitted", "graded", "pending_review")
                        or bool(sub.get("excused")),
                "open": not a.get("locked_for_user") and "none" not in a.get("submission_types", []),
            })
    return out


def milestone_text(a):
    """`2026-10-25 23:59 CSE 540｜Graded Quiz: Module 1（LockDown，24 分）`，不含勾选框。"""
    name = a["name"]
    tags = []
    if re.search(r"lockdown", name, re.I):
        name = re.sub(r"\s*-?\s*Requires Respondus LockDown Browser.*$", "", name, flags=re.I)
        tags.append("LockDown")
    if re.search(r"\(optional\)|request for faculty review", name, re.I):
        tags.append("可选")
    name = re.sub(r"\s+", " ", name).strip()
    if a["points"]:
        tags.append(f"{a['points']:g} 分")
    return f"{a['due']:%Y-%m-%d %H:%M} {a['course']}｜{name}" + (f"（{'，'.join(tags)}）" if tags else "")


def item_key(text):
    """去掉日期/时间和尾部状态标记，用「课程｜作业」匹配新旧条目。"""
    text = re.sub(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?\s*", "", text)
    return re.sub(r"\s*❌.*$", "", text).split("（")[0].strip()


def scaffold(prefix, students):
    return f"""---
name: 课程作业（{prefix}）
status: active
priority: P1
deadline:
weekly:
collaborators: []
---

## 目标
按时完成 {' / '.join(students)} 的作业、quiz、讨论和课程项目，不漏交。截止时间来自 Canvas，视为硬截止。

## 里程碑
{SYNC_BEGIN}
{SYNC_END}

## 下一步行动

## 等待他人

## 日志
- {date.today()}：新建项目，作业清单由 `scripts/canvas.py --sync` 从 Canvas 自动同步
"""


def sync(prefix, today):
    courses = semester_courses(prefix)
    if not COURSEWORK.exists():
        COURSEWORK.write_text(scaffold(prefix, [short(c) for c in courses if not is_ta(c)]), encoding="utf-8")
    text = COURSEWORK.read_text(encoding="utf-8")
    if SYNC_BEGIN not in text or SYNC_END not in text:
        sys.exit(f"{COURSEWORK.name} 缺少 canvas:begin/end 标记，未同步。")
    head, rest = text.split(SYNC_BEGIN, 1)
    old_block, tail = rest.split(SYNC_END, 1)
    checked = {item_key(l.strip()[6:]) for l in old_block.splitlines()  # 手动勾选（❌ 标记是脚本打的，不算）
               if l.strip().lower().startswith("- [x]") and "❌" not in l}

    now = datetime.now(TZ)
    lines, nxt = [], None
    for a in sorted(assignments(courses), key=lambda a: (a["due"], a["course"], a["name"])):
        t = milestone_text(a)
        done = a["done"] or item_key(t) in checked
        if not done and a["due"] < now and not a["open"]:
            lines.append(f"- [x] {t} ❌ 已错过（已锁定）")
            continue
        lines.append(f"- [{'x' if done else ' '}] {t}")
        if not done and a["due"] >= now and nxt is None:
            nxt = a["due"].date()

    new = head + SYNC_BEGIN + "\n" + "\n".join(lines) + ("\n" if lines else "") + SYNC_END + tail
    new = re.sub(r"^deadline:.*$", f"deadline: {nxt or ''}", new, count=1, flags=re.M)
    open_n = sum(1 for l in lines if l.startswith("- [ ]"))
    if new == text:
        print(f"Canvas 同步：无变化（{len(lines)} 项，未完成 {open_n}，最近截止 {nxt or '无'}）")
        return
    COURSEWORK.write_text(new, encoding="utf-8")
    rel = str(COURSEWORK.relative_to(ROOT))
    git_commit([rel], "canvas: sync coursework")
    print(f"Canvas 同步：已更新 {rel}（{len(lines)} 项，未完成 {open_n}，最近截止 {nxt or '无'}）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--term")
    ap.add_argument("--date", type=date.fromisoformat, default=date.today())
    ap.add_argument("--announce-days", type=int, default=3)
    ap.add_argument("--sync", action="store_true", help="同步作业到 projects/coursework.md")
    args = ap.parse_args()
    today = args.date
    prefix = args.term or term_prefix(today)

    if not CFG["canvas"]["enabled"] or not CFG["canvas"]["url"]:
        sys.exit("Canvas 未启用：在 config.toml 的 [canvas] 里设置 enabled 和 url。")
    if not TOKEN_FILE.exists():
        sys.exit(f"缺少 {TOKEN_FILE}，请先在 Canvas 生成访问令牌并写入该文件。")

    if args.sync:
        return sync(prefix, today)

    courses = semester_courses(prefix)
    if not courses:
        print(f"## Canvas（{today}）\n没有找到学期前缀为 {prefix} 的课程。")
        return

    horizon = datetime.combine(today + timedelta(days=args.days), datetime.max.time(), TZ)
    now = datetime.now(TZ) if args.date == date.today() else datetime.combine(today, datetime.min.time(), TZ)
    lookback = now - timedelta(days=30)
    upcoming, overdue = [], []
    student, ta = [], []

    for c in courses:
        (ta if is_ta(c) else student).append(short(c))
    for a in assignments(courses):
        due = a["due"]
        if now <= due <= horizon:
            upcoming.append((due, a["course"], a["name"], a["points"], a["done"]))
        elif lookback <= due < now and not a["done"] and a["open"]:  # 已锁定的补交不了，不再提醒
            overdue.append((due, a["course"], a["name"], a["points"]))

    since = (now - timedelta(days=args.announce_days)).isoformat()
    anns = get("announcements", {"context_codes[]": [f"course_{c['id']}" for c in courses],
                                 "start_date": since, "end_date": now.isoformat(), "per_page": 50})
    cname = {f"course_{c['id']}": short(c) for c in courses}

    print(f"## Canvas（{today}，学期 {prefix}）")
    print(f"选课：{', '.join(student) or '无'}；TA：{', '.join(ta) or '无'}\n")

    print(f"### 未来 {args.days} 天截止（学生）")
    if upcoming:
        print("| 截止 | 课程 | 作业 | 分值 | 状态 |\n|---|---|---|---|---|")
        for due, cn, name, pts, done in sorted(upcoming):
            print(f"| {fmt(due, today)} | {cn} | {name} | {pts or '-'} | {'✅ 已交' if done else '☐ 未交'} |")
    else:
        print("无")

    print("\n### 逾期未交、仍可补交（近 30 天）")
    if overdue:
        for due, cn, name, pts in sorted(overdue):
            print(f"- 🔴 {cn}：{name}（截止 {fmt(due, today)}，{pts or '-'} 分）")
    else:
        print("无")

    print(f"\n### 近 {args.announce_days} 天公告")
    if anns:
        for a in sorted(anns, key=lambda a: a.get("posted_at") or "", reverse=True):
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", a.get("message") or "")).strip()
            print(f"- {cname.get(a.get('context_code'), '')} | {to_local(a.get('posted_at')):%m-%d %H:%M} | "
                  f"{a['title']}：{text[:150]}{'…' if len(text) > 150 else ''}")
    else:
        print("无")


if __name__ == "__main__":
    main()
