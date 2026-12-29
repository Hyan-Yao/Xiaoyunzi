#!/usr/bin/env python3
"""早报 / 周回顾：用 headless Claude Code 整理当天情况，生成建议计划并发邮件。

用法：
  python3 scripts/morning.py              # 生成并发送到 config.toml 的 [mail] to
  python3 scripts/morning.py --dry-run    # 只生成，打印到终端，不发送
  python3 scripts/morning.py --to a@b.c   # 发给其他地址
  python3 scripts/morning.py --weekly     # 周回顾（本周完成 / 未完成 / 周末是否要补）

定时运行用 deploy/ 里的 systemd 定时器（工作日 07:00、周五 15:00）。
Claude 以只读权限运行（工具白名单，禁止 Edit/Write），存档在 logs/morning/ 和 logs/weekly/。
邮件内容由 morning_prompt.md / weekly_prompt.md 控制，其中 {{#canvas}}…{{/canvas}} 这类段落只在对应集成启用时保留。
"""
import argparse
import html
import os
import re
import smtplib
import subprocess
import sys
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import CFG, ROOT, secret_path, tz  # noqa: E402

NAME = CFG["assistant"]["name"]
MAIL = CFG["mail"]
FEATURES = {k: CFG[k]["enabled"] for k in ("google", "canvas", "hpc")}
LOG_DIR = ROOT / "logs" / "morning"
PROMPT_FILE = ROOT / "scripts" / "morning_prompt.md"
WEEKLY_LOG_DIR = ROOT / "logs" / "weekly"
WEEKLY_PROMPT_FILE = ROOT / "scripts" / "weekly_prompt.md"
CLAUDE = os.path.expanduser(CFG["assistant"]["claude"])
CLAUDE_TIMEOUT = 15 * 60
WEEKDAY_CN = "一二三四五六日"

# 只读工具：读文件、跑体检脚本；日历/邮件只在 [google] 启用时放行
ALLOWED_TOOLS = [
    "Read", "Glob", "Grep",
    "Bash(python3 scripts/check.py:*)",
    "Bash(python3 scripts/done.py:*)",
]
if FEATURES["canvas"]:
    ALLOWED_TOOLS.append("Bash(python3 scripts/canvas.py:*)")
if FEATURES["hpc"]:
    ALLOWED_TOOLS.append("Bash(python3 scripts/hpc.py --cached:*)")
if FEATURES["google"]:
    ALLOWED_TOOLS += ["mcp__google__" + t for t in (
        "get_events", "list_calendars", "query_freebusy", "search_gmail_messages", "get_gmail_message_content",
        "get_gmail_messages_content_batch", "get_gmail_thread_content", "get_gmail_threads_content_batch")]
DISALLOWED_TOOLS = ["Edit", "Write", "NotebookEdit"]


def render(template, values):
    """去掉未启用集成的段落，再填占位符。"""
    for key, on in FEATURES.items():
        template = re.sub(r"\{\{#%s\}\}(.*?)\{\{/%s\}\}\n?" % (key, key), (lambda m: m.group(1)) if on else "", template, flags=re.S)
    url = (CFG["web"]["urls"] or [f"http://localhost:{CFG['web']['port']}"])[0]
    common = {"NAME": NAME, "EMAIL": CFG["google"]["email"], "TZ": str(tz()), "HOURS": CFG["assistant"]["work_hours"], "URL": url}
    for key, value in {**common, **values}.items():
        template = template.replace("{%s}" % key, value)
    return template


def done_summary(today, monday):
    """每天一次：LLM 精简「已完成」并存 logs/done/（工作台首页读它），返回给邮件用的文本。"""
    import done
    try:
        s = done.summarize(done.collect(today, monday), "上周" if monday else "本周")
        done.save_summary(s, today)
        return done.summary_markdown(s)
    except Exception as e:  # noqa: BLE001 — 失败时让早报里的 Claude 自己读 done.py
        print(f"{datetime.now():%F %T} done summary failed: {e}", file=sys.stderr)
        return "（摘要生成失败）"


def build_prompt(today):
    weekday = "周" + WEEKDAY_CN[today.weekday()]
    monday = today.weekday() == 0
    window = "72 小时" if monday else "24 小时"
    # 周一早上本周还没有进展，改看上周
    done_cmd = "python3 scripts/done.py --last-week" if monday else "python3 scripts/done.py"
    return render(PROMPT_FILE.read_text(encoding="utf-8"), {
        "DATE": today.isoformat(), "WEEKDAY": weekday, "MAIL_WINDOW": window, "DONE_CMD": done_cmd,
        "DONE_LABEL": "上周" if monday else "本周", "DONE_SUMMARY": done_summary(today, monday)})


def build_weekly_prompt(today):
    week_start = today - timedelta(days=today.weekday())
    saturday = week_start + timedelta(days=5)
    return render(WEEKLY_PROMPT_FILE.read_text(encoding="utf-8"), {
        "DATE": today.isoformat(), "WEEKDAY": "周" + WEEKDAY_CN[today.weekday()],
        "WEEK_START": week_start.isoformat(), "WEEKEND_START": saturday.isoformat(),
        "NEXT_FRIDAY": (week_start + timedelta(days=11)).isoformat()})


def run_claude(prompt):
    cmd = [CLAUDE, "-p", prompt,
           "--allowedTools", ",".join(ALLOWED_TOOLS),
           "--disallowedTools", ",".join(DISALLOWED_TOOLS)]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=CLAUDE_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {r.stderr.strip()[-2000:]}")
    return r.stdout.strip()


def parse_output(out, today):
    m = re.search(r"^SUBJECT:\s*(.+)$", out, re.M)
    if not m:
        raise RuntimeError("claude 输出缺少 SUBJECT 行:\n" + out[:2000])
    subject = m.group(1).strip()
    body = out[m.end():].strip()
    body = re.sub(r"^```(?:html)?\s*|\s*```$", "", body)  # 防御性去掉代码围栏
    return subject, body


def fallback(today, err, weekly=False):
    """Claude 失败时，至少把 done.py 的完成情况和 check.py 的预警发出去。"""
    def run(script):
        return subprocess.run([sys.executable, f"scripts/{script}"], cwd=ROOT,
                              capture_output=True, text=True).stdout
    kind = "周回顾" if weekly else "早报"
    subject = f"[{NAME}] {today} {kind}（降级版：Claude 生成失败）"
    body = (f"<p style='color:#c0392b'>Claude 生成{kind}失败：{html.escape(str(err))}</p>"
            f"<p>以下是 scripts/done.py 和 scripts/check.py 的输出：</p>"
            f"<pre>{html.escape(run('done.py'))}</pre><pre>{html.escape(run('check.py'))}</pre>")
    return subject, body


def html_to_text(body):
    text = re.sub(r"<(br|/p|/tr|/li|/h\d|/div)[^>]*>", "\n", body, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(re.sub(r"\n{3,}", "\n\n", text)).strip()


def send_mail(to, subject, body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((NAME, MAIL["from"] or MAIL["to"]))
    msg["To"] = to
    msg.set_content(html_to_text(body))
    msg.add_alternative(
        "<div style='font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
        f"font-size:14px;line-height:1.5;color:#222;max-width:760px'>{body}</div>",
        subtype="html")
    cls = smtplib.SMTP_SSL if MAIL["security"] == "ssl" else smtplib.SMTP
    with cls(MAIL["host"], MAIL["port"], timeout=30) as smtp:
        if MAIL["security"] == "starttls":
            smtp.starttls()
        if MAIL["user"]:
            smtp.login(MAIL["user"], secret_path(MAIL["password_file"]).read_text(encoding="utf-8").strip())
        smtp.send_message(msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只生成不发送")
    ap.add_argument("--to", default=MAIL["to"])
    ap.add_argument("--weekly", action="store_true", help="周回顾而不是早报")
    args = ap.parse_args()

    today = date.today()
    if not args.dry_run and not (args.to and MAIL["host"]):
        sys.exit("没有配置邮件：在 config.toml 的 [mail] 里填 to 和 host，或用 --dry-run 只看结果。")
    if MAIL["security"] not in ("starttls", "ssl", "none"):
        sys.exit("[mail] security 只能是 starttls / ssl / none")
    if FEATURES["canvas"]:  # 先同步作业，让 check.py 的预警包含课程截止
        subprocess.run([sys.executable, "scripts/canvas.py", "--sync"], cwd=ROOT, timeout=120)
    if FEATURES["hpc"]:  # 刷新集群快照；Claude 只读快照，不直接连集群
        subprocess.run([sys.executable, "scripts/hpc.py", "--brief"], cwd=ROOT, timeout=120,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        prompt = build_weekly_prompt(today) if args.weekly else build_prompt(today)
        subject, body = parse_output(run_claude(prompt), today)
    except Exception as e:  # noqa: BLE001 — 任何失败都降级发送
        print(f"{datetime.now():%F %T} claude failed: {e}", file=sys.stderr)
        subject, body = fallback(today, e, args.weekly)

    log_dir = WEEKLY_LOG_DIR if args.weekly else LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"{today}.html").write_text(f"<!-- {subject} -->\n{body}\n", encoding="utf-8")

    if args.dry_run:
        print(subject)
        print(body)
        return
    send_mail(args.to, subject, body)
    print(f"{datetime.now():%F %T} sent to {args.to}: {subject}")


if __name__ == "__main__":
    main()
