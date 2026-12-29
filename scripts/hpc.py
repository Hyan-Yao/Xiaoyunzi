#!/usr/bin/env python3
"""集群（HPC）体检：经 SSH 只读查询 Slurm 集群的作业、配额、机时余额。

用法：
  python3 scripts/hpc.py                  # 查询所有集群并打印报告（连不上的用上次快照）
  python3 scripts/hpc.py --brief          # 只输出要点（SessionStart hook / 早报用）
  python3 scripts/hpc.py --cached         # 不连 SSH，只读上次快照
  python3 scripts/hpc.py --hosts mycluster    # 只查指定集群（逗号分隔）
  python3 scripts/hpc.py --json           # 输出 JSON

集群列表是 config.toml 的 [hpc] hosts（~/.ssh/config 里的主机别名）。
认证：脚本绝不替你输密码或过两步验证（BatchMode=yes）。需要两步验证的集群，在 ~/.ssh/config 开 ControlMaster，
先在终端里 `ssh -fN <主机>` 手动登录一次，之后复用这条后台连接。登录节点限制进程时长的，
用 [hpc] master_max_days 让本脚本到期前主动断开。

只读：远端只跑 squeue / sacct / 配额 / 余额查询，不提交、不取消作业，不在登录节点上计算。
每台集群的结果存到 logs/hpc/<host>.json，连不上时沿用上次快照并标注时间。
项目 frontmatter `compute: mycluster:exp_; other` 把作业（按作业名前缀）归到项目。
"""
import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import CFG  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "logs" / "hpc"
HOSTS = CFG["hpc"]["hosts"]
SSH_TIMEOUT = 60
STALE_HOURS = 1            # jarvis-hpc.timer 每 30 分钟刷新；超过 1h 没刷新 = 连接已断，提示重新登录
QUOTA_WARN_PCT = 90        # 配额用量 ≥90%（软上限）→ 预警
BALANCE_WARN_PCT = 20      # 机时余额 <20% → 预警
MASTER_MAX_SEC = int(CFG["hpc"]["master_max_days"] * 86400)
BAD_STATES = {"FAILED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "PREEMPTED"}

# 远端只读查询；每段以 @@名字 开头，命令缺失时该段为空
REMOTE = r"""
echo @@squeue; timeout 20 squeue -u "$USER" -h -o '%i|%j|%T|%M|%l|%D|%R|%P|%a|%V' 2>&1
echo @@sacct; timeout 20 sacct -u "$USER" -S now-2days -X -n -P -o JobID,JobName,State,Elapsed,End,ExitCode,Partition,Account 2>&1
echo @@quota; for c in quota myquota; do command -v $c >/dev/null && { timeout 20 $c 2>&1 | head -40; break; }; done
echo @@accounts; for c in accounts mybalance myfairshare; do command -v $c >/dev/null && { echo "\$ $c"; timeout 20 $c 2>&1 | head -40; break; }; done
true
"""


def ssh(host, script):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ForwardX11=no", host, "bash -s"]
    return subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=SSH_TIMEOUT)


def parse_sections(out):
    secs, cur = {}, None
    for line in out.splitlines():
        if line.startswith("@@"):
            cur = line[2:].strip()
            secs[cur] = []
        elif cur:
            secs[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in secs.items()}


def parse_queue(text):
    keys = ["id", "name", "state", "time", "limit", "nodes", "reason", "partition", "account", "submit"]
    return [dict(zip(keys, l.split("|"))) for l in text.splitlines() if l.count("|") >= len(keys) - 1]


def parse_sacct(text):
    keys = ["id", "name", "state", "elapsed", "end", "exit", "partition", "account"]
    jobs = []
    for l in text.splitlines():
        f = l.split("|")
        if len(f) < len(keys):
            continue
        j = dict(zip(keys, f))
        j["state"] = j["state"].split()[0]  # "CANCELLED by 123" → CANCELLED
        if j["state"] in ("RUNNING", "PENDING", "REQUEUED", "SUSPENDED"):
            continue  # 仍在跑的看 squeue
        jobs.append(j)
    return jobs


UNITS = {"": 1, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15}


def size(cell):
    m = re.fullmatch(r"([\d.]+)\s*([KMGTP]?)i?B?", cell.strip(), re.I)
    return float(m.group(1)) * UNITS[m.group(2).upper()] if m else None


def quota_alerts(text):
    """配额告急的行。支持两种输出：带百分比的行，以及这种表格
    `| 路径 | 已用 | 软上限 | 硬上限 | 文件数 | 软上限 | 硬上限 |`（按 已用/软上限 计算）。"""
    out = []
    for l in text.splitlines():
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if l.lstrip().startswith("|") and len(cells) >= 7 and cells[0].startswith("/"):
            for kind, used, soft in (("空间", cells[1], cells[2]), ("文件数", cells[4], cells[5])):
                u, q = size(used), size(soft)
                if u is not None and q and u / q * 100 >= QUOTA_WARN_PCT:
                    out.append(f"{cells[0]} {kind} {used}/{soft}（{u / q:.0%}）")
            continue
        if any(float(p) >= QUOTA_WARN_PCT for p in re.findall(r"(\d{1,3}(?:\.\d+)?)\s*%", l)):
            out.append(l.strip())
    return out


def parse_balances(text):
    """`accounts` 命令的输出：账号  余额(小时)  总额(小时)  项目 → [{account, balance, deposited, project}]"""
    out = []
    for l in text.splitlines():
        m = re.match(r"^(\S+)\s+(-?[\d.]+)\s+([\d.]+)\s*(.*)$", l.strip())
        if m:
            out.append({"account": m.group(1), "balance": float(m.group(2)),
                        "deposited": float(m.group(3)), "project": m.group(4).strip()})
    return out


def fetch(host):
    now = datetime.now().isoformat(timespec="seconds")
    path = CACHE / f"{host}.json"
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {"host": host, "fetched": None}
    try:
        r = ssh(host, REMOTE)
        ok = r.returncode == 0 and "@@squeue" in r.stdout
        err = "" if ok else (r.stderr.strip().splitlines() or ["ssh 失败"])[-1]
    except subprocess.TimeoutExpired:
        ok, err = False, f"ssh 超时（{SSH_TIMEOUT}s）"
    if not ok:
        old.update(connected=False, error=err, last_attempt=now)
        snap = old
    else:
        s = parse_sections(r.stdout)
        snap = {
            "host": host, "connected": True, "error": "", "fetched": now, "last_attempt": now,
            "queue": parse_queue(s.get("squeue", "")),
            "recent": parse_sacct(s.get("sacct", "")),
            "quota_raw": s.get("quota", ""),
            "accounts_raw": s.get("accounts", ""),
        }
        snap["quota_alerts"] = quota_alerts(snap["quota_raw"])
        snap["balances"] = parse_balances(snap["accounts_raw"])
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def load_cached(host):
    try:
        return json.loads((CACHE / f"{host}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"host": host, "connected": False, "fetched": None, "error": "无快照"}


def project_rules():
    """projects/*.md frontmatter `compute:` → [(host, 前缀, 项目名)]"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check import parse_project  # noqa: E402
    rules = []
    for f in sorted((ROOT / "projects").glob("*.md")):
        if f.name.startswith("_"):
            continue
        p = parse_project(f)
        for part in (p.get("compute") or "").split(";"):
            part = part.strip()
            if part:
                host, _, prefix = part.partition(":")
                rules.append((host.strip(), prefix.strip(), p["name"]))
    return rules


def owner(host, job_name, rules):
    best = None
    for h, prefix, name in rules:
        if h.lower() == host.lower() and job_name.lower().startswith(prefix.lower()):
            if best is None or len(prefix) > len(best[0]):
                best = (prefix, name)
    return best[1] if best else ""


def annotate(snaps):
    rules = project_rules()
    for s in snaps:
        for j in s.get("queue", []) + s.get("recent", []):
            j["project"] = owner(s["host"], j.get("name", ""), rules)
        s["age_hours"] = None
        if s.get("fetched"):
            s["age_hours"] = round((datetime.now() - datetime.fromisoformat(s["fetched"])).total_seconds() / 3600, 1)
    return snaps


def status_line(s):
    if s.get("connected"):
        return f"已连接，数据 {s['fetched'][11:16]}" if s.get("age_hours") else "已连接"
    if not s.get("fetched"):
        return f"未登录（`ssh -fN {s['host']}` 后重试）"
    return f"未连接，快照来自 {s['fetched'][:16].replace('T', ' ')}（{s['age_hours']}h 前）"


def job_label(j):
    proj = f" → {j['project']}" if j.get("project") else ""
    return f"{j['id']} {j['name']}{proj}"


def summarize(s):
    """一台集群的要点：[(level, text)]，level ∈ red / yellow / info"""
    out, h = [], s["host"]
    q = s.get("queue", [])
    run = [j for j in q if j["state"] == "RUNNING"]
    pend = [j for j in q if j["state"] == "PENDING"]
    recent = s.get("recent", [])
    bad = [j for j in recent if j["state"] in BAD_STATES]
    done = [j for j in recent if j["state"] == "COMPLETED"]
    if not s.get("fetched"):
        return [("info", f"{h}：{status_line(s)}")]
    head = f"{h}：运行 {len(run)} / 排队 {len(pend)}；近 48h 完成 {len(done)}、异常 {len(bad)}"
    bal = s.get("balances", [])
    if bal:
        head += "；余额 " + "、".join(f"{b['account']} {b['balance']:g}/{b['deposited']:g}h" for b in bal)
    if not s.get("connected"):
        head += f"（{status_line(s)}）"
    out.append(("info", head))
    for j in bad:
        out.append(("red", f"{h}：作业 {job_label(j)} {j['state']}（exit {j['exit']}，结束于 {j['end'][:16].replace('T', ' ')}）"))
    for j in pend:
        if j["reason"] not in ("Priority", "Resources", "None", "BeginTime"):
            out.append(("yellow", f"{h}：作业 {job_label(j)} 排队受阻（{j['reason']}）"))
    for b in bal:
        if b["deposited"] and b["balance"] / b["deposited"] * 100 < BALANCE_WARN_PCT:
            out.append(("yellow", f"{h}：账号 {b['account']} 机时余额 {b['balance']:g}/{b['deposited']:g}h，不足 {BALANCE_WARN_PCT}%"))
    for l in s.get("quota_alerts", []):
        out.append(("yellow", f"{h}：配额接近上限 — {l}"))
    if not s.get("connected") and (s.get("age_hours") or 0) > STALE_HOURS:
        out.append(("info", f"⚪ {h}：未连接（快照 {s['age_hours']}h 前），需要时 `ssh -fN {h}` 登录"))
    return out


def print_brief(snaps):
    print("## 算力（HPC）")
    for s in snaps:
        for level, text in summarize(s):
            mark = {"red": "🔴 ", "yellow": "🟡 ", "info": ""}[level]
            print(f"- {mark}{text}")


def print_full(snaps):
    print_brief(snaps)
    for s in snaps:
        if not s.get("fetched"):
            continue
        print(f"\n### {s['host']}（{status_line(s)}）")
        q = s.get("queue", [])
        if q:
            print("| 作业 | 名称 | 状态 | 已用/上限 | 节点 | 分区 | 账号 | 原因/节点 | 项目 |")
            print("|---|---|---|---|---|---|---|---|---|")
            for j in q:
                print(f"| {j['id']} | {j['name']} | {j['state']} | {j['time']}/{j['limit']} | {j['nodes']} | "
                      f"{j['partition']} | {j['account']} | {j['reason']} | {j.get('project', '')} |")
        else:
            print("队列为空。")
        if s.get("recent"):
            print("\n近 48h 结束的作业：")
            for j in s["recent"]:
                print(f"- {j['id']} {j['name']} {j['state']} 用时 {j['elapsed']} 结束 {j['end']}"
                      + (f" → {j['project']}" if j.get("project") else ""))
        for key, title in (("accounts_raw", "机时余额"), ("quota_raw", "存储配额")):
            if s.get(key):
                print(f"\n{title}：\n```\n{s[key]}\n```")


def reap_old_masters(hosts):
    """ssh master 运行超过 MASTER_MAX_SEC 就 `ssh -O exit`，免得撞上登录节点的进程时长上限。只动本机连接。"""
    notes = []
    if not MASTER_MAX_SEC:
        return notes
    for h in hosts:
        r = subprocess.run(["ssh", "-O", "check", h], capture_output=True, text=True, timeout=10)
        m = re.search(r"pid=(\d+)", r.stderr + r.stdout)
        if r.returncode or not m:
            continue
        ps = subprocess.run(["ps", "-o", "etimes=", "-p", m.group(1)], capture_output=True, text=True)
        try:
            age = int(ps.stdout.strip())
        except ValueError:
            continue
        if age >= MASTER_MAX_SEC:
            subprocess.run(["ssh", "-O", "exit", h], capture_output=True, text=True, timeout=10)
            notes.append(f"{h}：连接已满 {age / 86400:.1f} 天，已自动断开")
    return notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", action="store_true")
    ap.add_argument("--cached", action="store_true", help="不连 SSH，只读快照")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--hosts", default=",".join(HOSTS))
    args = ap.parse_args()

    if not CFG["hpc"]["enabled"]:
        sys.exit("集群查询未启用：在 config.toml 的 [hpc] 里设置 enabled 和 hosts。")
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
    if not hosts:
        sys.exit("没有配置集群：在 config.toml 的 [hpc] hosts 里填 SSH 别名。")
    reaped = []
    if args.cached:
        snaps = [load_cached(h) for h in hosts]
    else:
        reaped = reap_old_masters(hosts)
        with ThreadPoolExecutor(len(hosts)) as ex:
            snaps = list(ex.map(fetch, hosts))
    snaps = annotate(snaps)
    if args.json:
        print(json.dumps(snaps, ensure_ascii=False, indent=1))
    elif args.brief:
        print_brief(snaps)
    else:
        print_full(snaps)
    for n in reaped:
        print(f"- ℹ️ {n}", file=sys.stderr if args.json else sys.stdout)


if __name__ == "__main__":
    main()
