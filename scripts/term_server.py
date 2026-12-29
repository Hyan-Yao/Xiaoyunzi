"""悬浮终端的会话宿主（systemd 用户服务 jarvis-term）：只提供 /api/term（见 term.py），监听 127.0.0.1:8766。

与工作台（jarvis-dashboard，serve.py）分开运行：工作台把 /api/term 的 WebSocket 原样转发到这里，
所以重启工作台不会结束 Claude Code / Shell 会话，浏览器断开几秒后自动连回原会话。
只有改了 term.py / term_server.py 才需要重启本服务（会结束所有会话）。

  python3 scripts/term_server.py [--port 8766]
"""
import argparse
import http.server
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import term  # noqa: E402
from config import CFG  # noqa: E402

PORT = CFG["terminal"]["port"]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/term":
            term.handle(self, parse_qs(url.query))
        else:
            self.send_error(404)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()
    if not CFG["terminal"]["enabled"]:
        print("网页终端未启用（config.toml 的 [terminal] enabled）", file=sys.stderr)
        return 1
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"Jarvis 终端会话宿主：127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
