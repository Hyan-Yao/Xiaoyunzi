"""网页悬浮终端的后端：在 PTY 里运行 Claude Code CLI（或普通 shell），通过 WebSocket 连到浏览器里的 xterm.js。

- 可同时托管多个会话（网页上的标签页，MAX_SESSIONS 为 0 表示不限），工作目录都是 Jarvis 根目录。
  会话分两种：kind=claude（默认）跑 Claude Code，kind=shell 跑登录 shell（$SHELL -l）。
  浏览器断开后会话继续运行，重连时重放最近输出。
- WebSocket 上二进制帧是终端字节流；文本帧是 JSON 控制消息（会话列表、当前 sid、会话被关闭）。
- Claude Code 退出后，下一次按键会重新启动它。
- 权限确认、斜杠命令等全部由 CLI 自己处理，这里只是透传终端字节流。
- 只用标准库：WebSocket 按 RFC 6455 手写最小实现。
"""
import base64
import fcntl
import hashlib
import json
import re
import os
import pty
import secrets
import signal
import socket
import struct
import termios
import threading
from pathlib import Path

from config import CFG

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
CLAUDE = os.path.expanduser(CFG["assistant"]["claude"])
SCROLLBACK = 400_000
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_SESSIONS = 0  # 0 = 不限
SHELL = os.environ.get("SHELL") or "/bin/bash"
TITLE_RE = re.compile(rb"\x1b\][02];([^\x07\x1b]*)(?:\x07|\x1b\\)")
# 回放缓冲放不下全部输出时，开头的模式设置会被挤掉，这里单独记住最新状态：全屏、鼠标跟踪、括号粘贴等
MODE_RE = re.compile(rb"\x1bc|\x1b\[\?([\d;]+)([hl])")
MODE_PARTIAL_RE = re.compile(rb"\x1b(?:\[(?:\?[\d;]*)?)?\Z")  # 控制序列可能被拆到两次 read
TRACKED_MODES = {b"1", b"25", b"47", b"1000", b"1002", b"1003", b"1004", b"1005", b"1006", b"1015", b"1047", b"1049", b"2004", b"2031"}
REPAINT_DELAY = 0.15
SEND_TIMEOUT = 15  # 秒。客户端不再接收时断开它，否则发送一直阻塞，整个会话都停住

# 只嵌在页面里，跨站页面拿不到，用来防止跨站 WebSocket 连接。
# 存在文件里供 jarvis-term（托管会话）和 jarvis-dashboard（出页面、转发）共用，两边各自重启都不变。
TOKEN_FILE = ROOT / ".secrets" / "term_token"


def _load_token():
    try:
        t = TOKEN_FILE.read_text().strip()
        if t:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(24)
    TOKEN_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, t.encode())
    finally:
        os.close(fd)
    return t


try:
    TOKEN = _load_token()
except FileExistsError:  # 两个服务同时首次启动
    TOKEN = TOKEN_FILE.read_text().strip()


class TermSession:
    def __init__(self, sid, kind="claude"):
        self.sid = sid
        self.kind = kind
        self.title = ""
        self.closed = False
        self.lock = threading.Lock()
        self.clients = set()
        self.buffer = bytearray()
        self.pid = None
        self.fd = None
        self.size = (32, 110)
        self.want_restart = False
        self.modes = {}
        self.mode_tail = b""
        self.truncated = False

    @property
    def alive(self):
        return self.pid is not None

    def start(self):
        with self.lock:
            if self.alive:
                return
            pid, fd = pty.fork()
            if pid == 0:  # 子进程
                os.chdir(ROOT)
                env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor",
                       "PATH": f"{HOME}/.local/bin:{os.environ.get('PATH', '/usr/bin:/bin')}"}
                try:
                    if self.kind == "shell":
                        os.execvpe(SHELL, [SHELL, "-l"], env)
                    os.execvpe(CLAUDE, [CLAUDE], env)
                finally:
                    os._exit(127)
            self.pid, self.fd = pid, fd
            self.modes.clear()
            self.mode_tail = b""
            self._resize_locked(*self.size)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        fd = self.fd
        while True:
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            self._broadcast(data)
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass
        with self.lock:
            self.pid, self.fd = None, None
            restart, self.want_restart = self.want_restart, False
        try:
            os.close(fd)
        except OSError:
            pass
        if self.closed:
            return
        notify_all()
        if restart:
            self._broadcast(b"\x1bc")  # 清屏后启动新会话
            self.start()
        else:
            name = "Shell" if self.kind == "shell" else "Claude Code"
            self._broadcast(f"\r\n\x1b[2m[{name} 已退出 · 按任意键重新启动]\x1b[0m\r\n".encode())

    def _broadcast(self, data):
        titles = TITLE_RE.findall(data)
        if titles:  # Claude Code 用 OSC 0/2 设置终端标题（对话主题），拿来当标签名
            title = titles[-1].decode("utf-8", "replace").strip()
            if title != self.title:
                self.title = title
                notify_all()
        with self.lock:
            self._track_modes(data)
            self.buffer += data
            if len(self.buffer) > SCROLLBACK:
                del self.buffer[:len(self.buffer) - SCROLLBACK]
                self.truncated = True
            clients = list(self.clients)
        for c in clients:
            c.send_binary(data)

    def _track_modes(self, data):
        chunk = self.mode_tail + data
        for m in MODE_RE.finditer(chunk):
            if m.group(1) is None:  # \x1bc 整体复位
                self.modes.clear()
                continue
            for n in m.group(1).split(b";"):
                if n in TRACKED_MODES:
                    self.modes[n] = m.group(2)
        tail = MODE_PARTIAL_RE.search(chunk)
        self.mode_tail = tail.group() if tail else b""

    def _mode_prefix(self):
        # 备用屏幕要先进入，后面的内容才会写到正确的屏幕上
        return b"".join(b"\x1b[?" + n + self.modes[n] for n in sorted(self.modes, key=lambda n: n != b"1049"))

    def write(self, text):
        if not self.alive:
            self.start()
            return
        try:
            os.write(self.fd, text.encode("utf-8"))
        except OSError:
            pass

    def _set_winsize_locked(self, rows, cols):
        if self.fd is not None:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _resize_locked(self, rows, cols):
        self.size = (rows, cols)
        self._set_winsize_locked(rows, cols)

    def resize(self, rows, cols):
        rows, cols = max(5, min(int(rows), 300)), max(20, min(int(cols), 500))
        with self.lock:
            self._resize_locked(rows, cols)

    def repaint(self):
        """短暂改变窗口高度，让程序收到 SIGWINCH 重绘整屏（尺寸没变时内核不发信号）。"""
        with self.lock:
            rows, cols = self.size
            self._set_winsize_locked(rows - 1 if rows > 5 else rows + 1, cols)
        threading.Timer(REPAINT_DELAY, self._restore_winsize).start()

    def _restore_winsize(self):
        with self.lock:
            self._set_winsize_locked(*self.size)

    def restart(self):
        with self.lock:
            pid = self.pid
            self.buffer.clear()
            self.truncated = False
            self.want_restart = bool(pid)
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:
            self.start()

    def attach(self, client):
        with self.lock:
            self.clients.add(client)
            backlog = bytes(self.buffer)
            truncated = self.truncated
            if truncated:  # 从下一个控制序列开始回放，避免半截序列显示成乱码
                backlog = self._mode_prefix() + backlog[max(backlog.find(b"\x1b"), 0):]
        if backlog:
            client.send_binary(backlog)
        if not self.alive:
            self.start()
        return truncated

    def detach(self, client):
        with self.lock:
            self.clients.discard(client)

    def close(self):
        with self.lock:
            self.closed = True
            pid, clients = self.pid, list(self.clients)
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for c in clients:
            c.send_json({"t": "closed", "sid": self.sid})


SESSIONS = {}  # sid -> TermSession，按创建顺序
SESSIONS_LOCK = threading.Lock()
_next_id = 1


def session_list():
    with SESSIONS_LOCK:
        return [{"sid": s.sid, "kind": s.kind, "title": s.title, "alive": s.alive} for s in SESSIONS.values()]


def notify_all():
    msg = {"t": "list", "list": session_list()}
    with SESSIONS_LOCK:
        sessions = list(SESSIONS.values())
    for s in sessions:
        with s.lock:
            clients = list(s.clients)
        for c in clients:
            c.send_json(msg)


def get_session(sid, kind="claude"):
    """sid='new' 新建 kind 类型的会话（达到上限时返回 None）；已存在的 sid 原样返回；否则取第一个现有会话，没有就新建。"""
    global _next_id
    with SESSIONS_LOCK:
        if sid != "new" and sid in SESSIONS:
            return SESSIONS[sid]
        if sid != "new" and SESSIONS:
            return next(iter(SESSIONS.values()))
        if MAX_SESSIONS and len(SESSIONS) >= MAX_SESSIONS:
            return None
        s = TermSession(str(_next_id), "shell" if kind == "shell" else "claude")
        _next_id += 1
        SESSIONS[s.sid] = s
    return s


def close_session(sid):
    with SESSIONS_LOCK:
        s = SESSIONS.pop(sid, None)
    if s:
        s.close()
        notify_all()


class WebSocket:
    def __init__(self, sock):
        self.sock = sock
        # 用 SO_SNDTIMEO 而不是 settimeout：后者也会让 recv 超时，而空闲连接的 recv 本来就要一直等
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", SEND_TIMEOUT, 0))
        self.send_lock = threading.Lock()
        self.closed = False

    def _send(self, opcode, payload):
        n = len(payload)
        if n < 126:
            header = struct.pack("!BB", 0x80 | opcode, n)
        elif n < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 126, n)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 127, n)
        with self.send_lock:
            if self.closed:
                return
            try:
                self.sock.sendall(header + payload)
            except OSError:
                self.closed = True
                try:  # 叫醒阻塞在 recv 的线程，走正常的断开流程；浏览器还活着的话会自动重连
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def send_binary(self, data):
        self._send(0x2, data)

    def send_json(self, obj):
        self._send(0x1, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf

    def recv(self):
        """返回 (opcode, payload)；连接关闭时抛 ConnectionError。"""
        message, first_op = b"", None
        while True:
            b1, b2 = self._recv_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._recv_exact(8))[0]
            if n > 4 * 1024 * 1024:
                raise ConnectionError
            mask = self._recv_exact(4) if b2 & 0x80 else b"\0\0\0\0"
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._recv_exact(n)))
            if opcode == 0x8:
                raise ConnectionError
            if opcode == 0x9:
                self._send(0xA, data)
                continue
            if opcode == 0xA:
                continue
            if first_op is None:
                first_op = opcode
            message += data
            if fin:
                return first_op, message


def handle(handler, query):
    """在 HTTP handler 线程里接管连接，直到 WebSocket 关闭。"""
    if query.get("token", [""])[0] != TOKEN:
        handler.send_error(403)
        return
    key = handler.headers.get("Sec-WebSocket-Key")
    if not key or "websocket" not in handler.headers.get("Upgrade", "").lower():
        handler.send_error(400)
        return
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
    # 浏览器要求握手响应是 HTTP/1.1（服务器其余部分用 HTTP/1.0），所以这里手写状态行
    handler.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
    handler.wfile.flush()
    handler.close_connection = True

    ws = WebSocket(handler.connection)
    if query.get("attach") and not SESSIONS:  # 网页停在主页时的后台连接：没有会话就不新建
        ws.send_json({"t": "empty"})
        ws.closed = True
        return
    session = get_session(query.get("sid", [""])[0], query.get("kind", ["claude"])[0])
    if session is None:
        ws.send_json({"t": "full", "max": MAX_SESSIONS, "list": session_list()})
        ws.closed = True
        return

    ws.send_json({"t": "hello", "sid": session.sid})
    needs_repaint = session.attach(ws)
    notify_all()
    try:
        while True:
            _, payload = ws.recv()
            try:
                msg = json.loads(payload)
            except (ValueError, UnicodeDecodeError):
                continue
            kind = msg.get("t")
            if kind == "i":
                session.write(str(msg.get("d", "")))
            elif kind == "r":
                session.resize(msg.get("r", 32), msg.get("c", 110))
                if needs_repaint:  # 回放不完整，等浏览器报告尺寸后重绘一次
                    needs_repaint = False
                    session.repaint()
            elif kind == "restart":
                session.restart()
            elif kind == "close":
                close_session(str(msg.get("sid") or session.sid))
    except (ConnectionError, OSError):
        pass
    finally:
        ws.closed = True
        session.detach(ws)
