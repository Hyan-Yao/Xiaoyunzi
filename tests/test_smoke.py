"""冒烟测试：在临时副本里跑通安装、体检、工作台和安全开关。仅依赖标准库。

  python3 -m unittest discover tests
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Smoke(unittest.TestCase):
    config = ""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "jarvis"
        shutil.copytree(REPO, self.root, ignore=shutil.ignore_patterns(".git", ".secrets", "config.toml", "logs", "uploads", "__pycache__"))
        for f in (self.root / "projects").glob("[!_]*.md"):
            f.unlink()
        # HOME 指到临时目录，测试碰不到真实的家目录
        self.env = {**os.environ, "HOME": str(self.tmp), "GIT_CONFIG_NOSYSTEM": "1"}
        self.env.pop("JARVIS_CONFIG", None)
        for cmd in (["git", "init", "-q"], ["git", "config", "user.name", "t"], ["git", "config", "user.email", "t@example.com"],
                    ["git", "add", "-A"], ["git", "commit", "-qm", "init"]):
            subprocess.run(cmd, cwd=self.root, env=self.env, check=True)
        self.port = free_port()
        (self.root / "config.toml").write_text(f"[web]\nport = {self.port}\n{self.config}", encoding="utf-8")
        self.run_ok("./install.sh", "--demo")
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.terminate()
            p.wait()
        shutil.rmtree(self.tmp)

    def run_ok(self, *cmd):
        r = subprocess.run(cmd, cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def serve(self, script="serve.py", port=None):
        self.procs.append(subprocess.Popen([sys.executable, f"scripts/{script}"], cwd=self.root, env=self.env, stdout=subprocess.DEVNULL))
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port or self.port), 1).close()
                return
            except OSError:
                time.sleep(0.05)
        self.fail(f"{script} 没有启动")

    def http(self, path, body=None, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers={k.replace("_", "-"): v for k, v in headers.items()},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()


class Defaults(Smoke):
    def test_cli(self):
        out = self.run_ok(sys.executable, "scripts/check.py")
        self.assertIn("🔴 示例：会议论文：6 天后截止", out)
        self.assertIn("等待他人已逾期", out)
        self.assertIn("日志 20 天未更新", out)
        self.assertIn("已完成", self.run_ok(sys.executable, "scripts/done.py"))
        self.assertIn("今天是", self.run_ok(".claude/hooks/session-start.sh"))

    def test_edit_commits(self):
        self.serve()
        code, page = self.http("/")
        self.assertEqual(code, 200)
        self.assertTrue("/static/term_widget" not in page and '"term_token":' not in page, "终端关闭时不应注入终端或 token")
        data = json.loads(self.http("/api/data", X_Jarvis="1")[1])
        p = next(p for p in data["projects"] if p["id"] == "demo-paper")
        a = p["actions"][0]
        code, _ = self.http("/api/toggle", {"path": "projects/demo-paper.md", "line": a["line"], "text": a["text"][:20]}, X_Jarvis="1")
        self.assertEqual(code, 200)
        self.assertIn("web: check", self.run_ok("git", "log", "-1", "--format=%s"))
        self.assertIn(a["text"], self.run_ok(sys.executable, "scripts/done.py"))
        self.assertEqual(self.http("/p/demo-paper")[0], 200)

    def test_guards(self):
        self.serve()
        self.assertEqual(self.http("/", Host="evil.example")[0], 403)
        self.assertEqual(self.http("/api/data", Host="evil.example", X_Jarvis="1")[0], 403)
        self.assertEqual(self.http("/api/inbox", {"text": "x"})[0], 403)
        for path in ("/api/term", "/api/fs/list", "/api/fs/raw?path=.bashrc", "/api/cc-usage"):
            self.assertEqual(self.http(path, X_Jarvis="1")[0], 404, path)
        self.assertEqual(self.http("/api/fs/write", {"path": "x", "content": "x"}, X_Jarvis="1")[0], 404)
        self.assertEqual(self.http("/api/share/add", {"path": "x"}, X_Jarvis="1")[0], 404)
        self.assertEqual(self.http("/api/save", {"path": "../x.md", "content": "x"}, X_Jarvis="1")[0], 400)

    def test_prompt(self):
        code = ("import sys; sys.path.insert(0, 'scripts'); import morning; from datetime import date;"
                "morning.done_summary = lambda *a: 'S'; print(morning.build_prompt(date.today()) + morning.build_weekly_prompt(date.today()))")
        out = self.run_ok(sys.executable, "-c", code)
        self.assertIsNone(re.search(r"\{\{|\{[A-Z_]+\}", out), "有没替换掉的占位符")
        self.assertNotIn("canvas.py", out)
        self.assertNotIn("mcp__google", out)


class AllOn(Smoke):
    def setUp(self):
        self.tport = free_port()
        self.config = (f'[terminal]\nenabled = true\nport = {self.tport}\n[share]\nenabled = true\n[google]\nenabled = true\nemail = "a@example.com"\n'
                       '[canvas]\nenabled = true\nurl = "https://canvas.example.edu"\n[hpc]\nenabled = true\nhosts = ["nohost"]\n')
        super().setUp()

    def test_features(self):
        self.serve("term_server.py", self.tport)
        self.serve()
        code, page = self.http("/")
        self.assertEqual(code, 200)
        self.assertTrue("/static/term_widget.js" in page)
        self.assertEqual(self.http("/api/term?token=wrong")[0], 403)
        self.assertEqual(self.http("/api/fs/list?path=jarvis", X_Jarvis="1")[0], 200)
        self.assertEqual(self.http("/api/fs/list?path=../..", X_Jarvis="1")[0], 400)
        code, body = self.http("/api/share/add", {"path": str(self.root / "README.md")}, X_Jarvis="1")
        self.assertEqual(code, 200, body)
        self.assertEqual(self.http("/api/share/add", {"path": str(self.root / ".secrets")}, X_Jarvis="1")[0], 400)
        self.run_ok(sys.executable, "scripts/hpc.py", "--cached")

    def test_units(self):
        self.env["JARVIS_UNIT_DIR"] = str(self.tmp / "units")
        self.run_ok("./install.sh", "--systemd")
        text = (self.tmp / "units/jarvis-dashboard.service").read_text()
        self.assertIn(str(self.root), text)
        self.assertNotRegex(text, r"@[A-Z]+@")
        self.assertTrue((self.tmp / "units/jarvis-term.service").exists())
        r = subprocess.run(["./install.sh", "--systemd"], cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(r.returncode, 1, "不带 --force 不应覆盖已有单元")


if __name__ == "__main__":
    unittest.main()
