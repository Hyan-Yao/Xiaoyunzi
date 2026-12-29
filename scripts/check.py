#!/usr/bin/env python3
"""Jarvis 项目体检：解析 projects/*.md，按 CLAUDE.md 规则算出预警。

用法：
  python3 scripts/check.py            # 完整报告（预警 + 项目总览表）
  python3 scripts/check.py --brief    # 只输出预警（SessionStart hook 用）
  python3 scripts/check.py --date 2026-10-20   # 以指定日期为「今天」

只读，不修改任何文件。仅依赖标准库。
"""
import argparse
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

DEADLINE_RED_DAYS = 7      # 截止 ≤7 天 → 红
DEADLINE_YELLOW_DAYS = 14  # 截止 ≤14 天 → 黄
HEAVY_OPEN_ACTIONS = 3     # 截止 ≤7 天且未完成行动 ≥3 → 工作量偏多
STALE_LOG_DAYS = 14        # active 项目日志 >14 天无更新 → 久未推进
PRIORITY_ORDER = {"P1": 1, "P2": 2, "P3": 3}
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WEEKDAY_CN = "一二三四五六日"


def parse_date(s):
    m = DATE_RE.search(s or "")
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(0))
    except ValueError:
        return None


def parse_weekly(value):
    """`weekly: Thu 组会; Mon 进度同步` → [(3, "组会"), (0, "进度同步")]"""
    out = []
    for part in value.split(";"):
        tokens = part.strip().split(None, 1)
        if tokens and tokens[0][:3].lower() in WEEKDAYS:
            out.append((WEEKDAYS[tokens[0][:3].lower()], tokens[1] if len(tokens) > 1 else "例行交付"))
    return out


STD_SECTIONS = {"目标", "里程碑", "下一步行动", "等待他人", "日志"}


def parse_project(path):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    meta, body_start = {}, 0
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            body_start = end + 1
            for line in lines[1:end]:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                v = v.split("#", 1)[0].strip()  # 去掉行内注释
                meta[k.strip()] = v
    body = "\n".join(lines[body_start:])

    # sections: 名称 → [(条目文本, 行号)]，行号从 0 开始，供网页编辑精确定位
    sections, cur = {}, None
    for i in range(body_start, len(lines)):
        line = lines[i]
        if line.startswith("## "):
            cur = line[3:].strip()
            sections[cur] = []
        elif cur and line.strip().startswith("- "):
            sections[cur].append((line.strip()[2:], i))

    def is_placeholder(item):
        return "待补充" in item or item.startswith("[ ] （")

    def todos(name):
        out = []
        for item, lineno in sections.get(name, []):
            if is_placeholder(item):
                continue
            done = item.lower().startswith("[x]")
            text = re.sub(r"^\[[ xX]\]\s*", "", item)
            out.append({"done": done, "text": text, "date": parse_date(text), "line": lineno})
        return out

    goal_lines = [l for l in body.split("## 目标", 1)[-1].split("##", 1)[0].splitlines() if l.strip()] \
        if "## 目标" in body else []
    log_dates = [d for d in (parse_date(i) for i, _ in sections.get("日志", [])) if d]

    return {
        "file": path.name,
        "name": meta.get("name") or path.stem,
        "status": meta.get("status", ""),
        "priority": meta.get("priority", ""),
        "deadline": parse_date(meta.get("deadline", "")),
        "venue": meta.get("venue", ""),
        "weekly": parse_weekly(meta.get("weekly", "")),
        "lead": meta.get("lead", ""),
        "notion_url": meta.get("notion_url", ""),
        "results": meta.get("results", ""),
        "compute": meta.get("compute", ""),
        "pinned": meta.get("pinned", "").lower() == "true",  # 侧栏「常驻」栏目
        "funding": meta.get("funding", "").lower() == "true",  # 侧栏项目名右侧的 funding 标签
        "has_goal": bool(goal_lines) and not any("待补充" in l for l in goal_lines),
        "goal": " ".join(l.strip() for l in goal_lines if "待补充" not in l),
        "logs": [i for i, _ in sections.get("日志", [])],
        "milestones": todos("里程碑"),
        "actions": todos("下一步行动"),
        "waiting": [i for i, _ in sections.get("等待他人", []) if not is_placeholder(i)],
        "last_log": max(log_dates) if log_dates else None,
        # 模板之外的自定义小节，工作台卡片/详情原样展示
        "extras": [{"title": k, "items": [i for i, _ in v]} for k, v in sections.items()
                   if k not in STD_SECTIONS and v],
    }


def analyze(projects, today):
    red, yellow, info = [], [], []
    for p in projects:
        if p["status"] == "done":
            continue
        n = p["name"]
        open_actions = [a for a in p["actions"] if not a["done"]]

        if p["deadline"]:
            days = (p["deadline"] - today).days
            if days < 0:
                red.append(f"{n}：截止日期 {p['deadline']} 已过 {-days} 天")
            elif days <= DEADLINE_RED_DAYS:
                heavy = f"，还有 {len(open_actions)} 项未完成行动，工作量偏多" \
                    if len(open_actions) >= HEAVY_OPEN_ACTIONS else ""
                red.append(f"{n}：{days} 天后截止（{p['deadline']}）{heavy}")
            elif days <= DEADLINE_YELLOW_DAYS:
                yellow.append(f"{n}：{days} 天后截止（{p['deadline']}）")

        for m in p["milestones"]:
            if m["done"] or not m["date"]:
                continue
            days = (m["date"] - today).days
            if days < 0:
                yellow.append(f"{n}：里程碑已逾期 —— {m['text']}")
            elif days <= DEADLINE_RED_DAYS:
                yellow.append(f"{n}：里程碑 {days} 天后到期 —— {m['text']}")

        for w in p["waiting"]:
            d = parse_date(w)
            if d and d < today:
                red.append(f"{n}：等待他人已逾期，需跟进 —— {w}")

        for wd, what in p["weekly"]:
            days = (wd - today.weekday()) % 7
            if days > 1:
                continue
            when = "今天" if days == 0 else "明天"
            since = (today - p["last_log"]).days if p["last_log"] else None
            note = "，本周日志还没有进展记录" if since is None or since >= 7 - days else ""
            line = f"{n}：{when}（周{WEEKDAY_CN[wd]}）{what}{note}"
            (red if days == 0 or note else yellow).append(line)

        if p["status"] == "active":
            if p["last_log"] is None:
                yellow.append(f"{n}：active 但没有任何日志")
            elif (today - p["last_log"]).days > STALE_LOG_DAYS:
                yellow.append(f"{n}：日志 {(today - p['last_log']).days} 天未更新 —— 继续 / 暂停 / 关闭？")

    return red, yellow, info


def sort_key(p):
    return (
        {"active": 0, "waiting": 1, "paused": 2, "done": 3}.get(p["status"], 4),
        p["deadline"] or date.max,
        PRIORITY_ORDER.get(p["priority"], 9),
        p["name"].lower(),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", action="store_true", help="只输出预警")
    ap.add_argument("--date", help="以该日期为今天（YYYY-MM-DD）")
    args = ap.parse_args()
    today = date.fromisoformat(args.date) if args.date else date.today()

    files = sorted(f for f in (ROOT / "projects").glob("*.md") if not f.name.startswith("_"))
    projects = sorted((parse_project(f) for f in files), key=sort_key)
    red, yellow, info = analyze(projects, today)

    print(f"## 预警（{today}）")
    if not (red or yellow):
        print("- 无紧急预警")
    for r in red:
        print(f"- 🔴 {r}")
    for y in yellow:
        print(f"- 🟡 {y}")
    if info:
        if args.brief:
            print(f"- ⚪ {len(info)} 个 active 项目信息不全（优先级/目标/下一步），运行 scripts/check.py 查看")
        else:
            for i in info:
                print(f"- ⚪ {i}")

    if args.brief:
        return

    print("\n## 项目总览")
    print("| 项目 | 状态 | 优先级 | 截止 | 剩余天数 | 每周例行 | 未完成行动 | 最近日志 | Venue |")
    print("|---|---|---|---|---|---|---|---|---|")
    for p in projects:
        dl = p["deadline"]
        left = str((dl - today).days) if dl else ""
        open_n = sum(1 for a in p["actions"] if not a["done"])
        weekly = "；".join(f"周{WEEKDAY_CN[wd]} {what}" for wd, what in p["weekly"])
        print(f"| {p['name']} | {p['status']} | {p['priority']} | {dl or ''} | {left} | {weekly} | "
              f"{open_n} | {p['last_log'] or ''} | {p['venue']} |")


if __name__ == "__main__":
    sys.exit(main())
