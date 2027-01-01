// Jarvis 悬浮 Claude Code 终端：主页、项目展示页（/p/<id>）、结果页（/p/<id>/files/…）共用同一份。
// serve.py 在页面里注入 window.JARVIS_TERM = { token, ctx } 后加载本文件；ctx 是本页对应的 @路径，
// 第一次打开且当前标签是 Claude Code 时填进输入框。会话在服务端常驻、当前标签记在 localStorage，换页面接着用同一个对话。
// 对外暴露 window.JarvisTerm（主页的文件管理器用它开 Shell、上传到指定文件夹）。
(() => {
if (window.JarvisTerm || window.top !== window) return;  // 嵌在 iframe 里的结果页不再放一个
const CFG = window.JARVIS_TERM || {};
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// 始终用自己的 toast：主页自带的层级低于终端面板，会被挡住
function toast(msg, bad = false) {
  let el = $(".jt-toast"); if (!el) { el = document.createElement("div"); el.className = "jt-toast"; document.body.appendChild(el); }
  el.textContent = msg; el.className = "jt-toast on" + (bad ? " bad" : "");
  clearTimeout(toast.t); toast.t = setTimeout(() => el.classList.remove("on"), 2200);
}
document.body.insertAdjacentHTML("beforeend", `
<button id="jtFab" title="打开 Claude Code 终端">✦ Claude Code</button>
<section class="term-panel" id="termPanel" aria-label="Claude Code 终端">
  <div class="term-h"><button class="term-tree-btn" id="termTreeBtn" title="文件（展开 / 收起目录树）" aria-pressed="false">🗂</button><span class="st" id="termSt"></span><button class="term-sw" id="termSw" aria-haspopup="true" aria-expanded="false"><span id="termSwName"></span><em id="termSwN"></em><b>▾</b></button>
    <button class="term-new" id="termNew" title="新开一个 Claude Code 对话（标签页）">＋</button><button class="term-new term-sh" id="termShell" title="新开一个 Shell（bash）标签">$_</button><span id="termMsg" style="color:#888;white-space:nowrap"></span>
    <div style="flex:1"></div>
    <button id="termUpBtn" title="上传文件 / 图片（也可直接拖进来，或在终端里粘贴截图）">📎</button>
    <button id="termDirBtn" title="上传文件夹（保留目录结构；也可把文件夹直接拖进来）">📁</button>
    <input type="file" id="termFile" multiple hidden><input type="file" id="termDir" webkitdirectory multiple hidden>
    <button id="termRestart" title="重启当前标签（Claude Code / Shell）">↻</button>
    <button id="termMax" title="最大化 / 还原">⤢</button>
    <button id="termTraceBtn" title="轨迹（展开 / 收起右侧栏）" aria-label="轨迹" aria-pressed="false"${CFG.trace ? "" : " hidden"}>👣</button>
    <button id="termMore" title="更多">⋯</button>
    <button id="termClose" title="收起（会话在后台继续）">✕</button></div>
  <div class="term-menu" id="termMenu"><button data-act="termShell">$_ 新开 Shell</button><button data-act="termUpBtn">📎 上传文件</button><button data-act="termDirBtn">📁 上传文件夹</button><button data-act="termPaste">📋 粘贴</button><button data-act="termRestart">↻ 重启当前标签</button></div><button id="termPaste" style="display:none"></button>
  <div class="term-list" id="termList"><div id="termRows"></div><button class="term-reopen" id="termReopen">⌂ 打开主页</button></div>
  <div class="term-up" id="termUp"></div>
  <div class="term-body">
  <aside class="term-tree" id="termTree" aria-label="文件">
    <div class="tt-bar"><select id="ttRoot" title="根目录"></select>
      <button data-tt="newfile" title="新建文件">＋📄</button><button data-tt="newdir" title="新建文件夹">＋📁</button>
      <button data-tt="hidden" title="显示隐藏文件">.*</button><button data-tt="reload" title="刷新">↻</button><button data-tt="hide" title="收起">«</button></div>
    <div class="tt-list" id="ttList"></div>
    <input type="file" id="ttFile" multiple hidden><input type="file" id="ttDir" webkitdirectory multiple hidden>
  </aside>
  <div class="tt-rz" id="ttRz" title="拖动调整宽度"></div>
  <div class="term-main">
  <div id="term"></div>
  <div class="term-ed" id="termEd"><div class="ed-bar"><span class="p" id="edPath"></span><span class="ed-acts" id="edActs"></span></div><div class="ed-body" id="edBody"></div></div>
  <div class="term-sel" id="termSel"><button data-sel="copy">复制</button><button data-sel="paste">粘贴</button><button data-sel="all">全选</button><button data-sel="cancel">取消</button></div>
  <div class="term-paste" id="termPasteBox"><textarea id="termPasteText" placeholder="长按这里粘贴" aria-label="要粘贴的内容"></textarea><div><button id="termPasteCancel">取消</button><button id="termPasteSend">发送</button></div></div>
  <div class="term-home" id="termHome">
    <div class="th-acts">
      <button data-home="claude"><b>✦</b>新建会话</button>
      <button data-home="shell"><b>$_</b>新建终端</button>
      <button data-home="upload"><b>📎</b>上传文件</button>
      <button data-home="files"><b>🗂</b>文件</button>
      ${CFG.trace ? `<button data-home="trace"><b>👣</b>轨迹</button>` : ""}
    </div>
    <div class="th-title">Claude 用量 <time id="termUsageAt"></time></div>
    <div class="th-usage" id="termUsage"><div class="th-empty">读取中…</div></div>
    <div class="th-title">Codex 用量 <time id="termCodexAt"></time></div>
    <div class="th-usage" id="termCodex"><div class="th-empty">读取中…</div></div>
    ${CFG.traffic ? `<div class="th-title">流量</div><div class="th-usage" id="termTraffic"><div class="th-empty">读取中…</div></div>` : ""}
    <div class="th-title">过往会话</div>
    <div class="th-hist" id="termHist"></div>
    <button class="th-more" id="termHistMore">显示更多</button>
  </div>
  <div class="term-drop">松手上传到 uploads/（文件或文件夹），路径会填进当前对话</div>
  </div>
  <div class="tr-rz" id="trRz" title="拖动调整宽度"></div>
  <aside class="term-trace" id="termTrace" aria-label="轨迹">
    <div class="tr-bar"><b>👣 轨迹</b><a id="trFull" href="/trace" target="_blank" rel="noopener">打开完整页 ↗</a><button id="trHide" title="收起" aria-label="收起轨迹">»</button></div>
    <div class="tr-body" id="trBody"></div>
  </aside></div>
  <div class="term-rz l" data-rz="l"></div><div class="term-rz r" data-rz="r"></div><div class="term-rz t" data-rz="t"></div><div class="term-rz b" data-rz="b"></div><div class="term-rz tl" data-rz="tl"></div><div class="term-rz tr" data-rz="tr"></div><div class="term-rz bl" data-rz="bl"></div><div class="term-rz br" data-rz="br"></div>
</section>
`);

const TERM_TOKEN = CFG.token || "";
const XTERM_CDN = "https://cdn.jsdelivr.net/npm/xterm@5.3.0", FIT_CDN = "https://cdn.jsdelivr.net/npm/xterm-addon-fit@0.8.0";
const T = { xterm: null, fit: null, ws: null, open: false, retry: 0, pending: "", sid: "", prevSid: "", list: [], newKind: "claude", home: false, live: false, homePaths: [], dragging: false, resume: "", onOutput: null };
try { T.sid = localStorage.getItem("jarvis-term-sid") || ""; } catch (e) {}
// 编辑器标签：和会话 / Shell 同排在一个列表里，只存在于本浏览器（打开的文件路径记在 localStorage，内容按需重新读取）
const ED = { tabs: [], cm: null, cmP: null };
const ED_KEY = "jarvis-term-ed";
try { const v = JSON.parse(localStorage.getItem(ED_KEY)) || {}; ED.tabs = (v.tabs || []).map(path => ({ path })); T.edResume = v.cur || ""; } catch (e) {}
T.ed = null;
const loadScript = src => new Promise((res, rej) => { const el = document.createElement("script"); el.src = src; el.onload = res; el.onerror = rej; document.head.appendChild(el); });
function termStatus(cls, msg) { $("#termSt").className = "st " + cls; $("#termMsg").textContent = msg; }
// ---- 复制粘贴 ----
// 先在当前用户手势里同步 execCommand（Mac 上的 Chrome/Safari 在异步回调里会拒绝），不行再试 Clipboard API
function copyText(t, failMsg = "浏览器拒绝写剪贴板，改用 Shift+拖动选择后复制") {
  const done = ok => ok ? toast("已复制") : toast(failMsg, true);
  const prev = document.activeElement;
  let ok = false;
  try {
    const a = document.createElement("textarea"); a.value = t; a.setAttribute("readonly", ""); a.style.cssText = "position:fixed;top:0;left:0;opacity:0";
    document.body.appendChild(a); a.select(); ok = document.execCommand("copy"); a.remove();
  } catch (e) {}
  if (prev && prev.focus) prev.focus({ preventScroll: true });
  if (ok) return done(true);
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(() => done(true), () => done(false));
  else done(false);
}
// xterm.paste 会按 bracketed paste 发送，多行内容不会逐行执行。浏览器拒绝读剪贴板时改用输入框，靠系统粘贴
async function pasteClip() {
  hideSel();
  let t = null;
  try { t = await navigator.clipboard.readText(); } catch (e) {}
  if (t === null) { $("#termPasteText").value = ""; $("#termPasteBox").classList.add("on"); $("#termPasteText").focus(); }
  else if (t) T.xterm.paste(t);
  else toast("剪贴板是空的");
}
// 操作条：复制的是松手时的内容，之后屏幕刷新也不会变
function refreshSel() {
  const has = T.xterm.hasSelection();
  T.selText = has ? T.xterm.getSelection() : "";
  $('#termSel [data-sel="copy"]').style.display = has ? "" : "none";
}
function showSel(x, y) {
  const bar = $("#termSel"), p = $(".term-main").getBoundingClientRect();
  refreshSel(); bar.classList.add("on");
  const w = bar.offsetWidth, h = bar.offsetHeight;
  let top = y - p.top - h - 16;
  if (top < 8) top = y - p.top + 28;
  bar.style.left = `${Math.max(8, Math.min(p.width - w - 8, x - p.left - w / 2))}px`;
  bar.style.top = `${Math.min(p.height - h - 8, top)}px`;
}
function hideSel() { $("#termSel").classList.remove("on"); if (T.xterm) T.xterm.clearSelection(); }
async function ensureXterm() {
  if (T.xterm) return;
  const css = document.createElement("link"); css.rel = "stylesheet"; css.href = `${XTERM_CDN}/css/xterm.css`; document.head.appendChild(css);
  await loadScript(`${XTERM_CDN}/lib/xterm.js`); await loadScript(`${FIT_CDN}/lib/xterm-addon-fit.js`);
  T.xterm = new Terminal({ fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Noto Sans Mono CJK SC", monospace', fontSize: 13,
    cursorBlink: true, scrollback: 5000, macOptionClickForcesSelection: true, theme: { background: "#1e1e1e", foreground: "#e6e6e6", cursor: "#e6e6e6", selectionBackground: "#264f78" } });
  T.fit = new FitAddon.FitAddon(); T.xterm.loadAddon(T.fit); T.xterm.open($("#term"));
  // 手机中文输入法：按键报 keyCode 229 后 xterm 会忽略 insertText，只靠比对 textarea 补发，
  // 未在候选状态下敲的空格常被漏掉。若输入法插入了文字而 xterm 随后没有发出任何数据，就由这里补发。
  let imeSent = false;
  T.xterm.onData(d => { imeSent = true; termSend({ t: "i", d }); });
  const ta = T.xterm.textarea;
  ta.addEventListener("keydown", () => { imeSent = false; }, true);
  ta.addEventListener("input", e => {
    if (e.isComposing || e.inputType !== "insertText" || !e.data) return;
    const d = e.data === "　" ? " " : e.data;  // 全角空格按普通空格发
    setTimeout(() => { if (!imeSent) { imeSent = true; termSend({ t: "i", d }); } }, 50);
  });
  T.xterm.onResize(({ cols, rows }) => termSend({ t: "r", c: cols, r: rows }));
  // 复制：Claude Code 全屏模式开了鼠标跟踪，拖动选中后用 OSC 52 请求写剪贴板，xterm.js 默认不处理，这里接住。
  // Shift（Mac 上也可用 Option）+拖动和 Shell 里的拖动是 xterm 原生选择，松手自动复制；没有选区时 Ctrl+C 照常发中断。
  T.xterm.parser.registerOscHandler(52, data => {
    const b64 = data.slice(data.indexOf(";") + 1);
    if (!b64 || b64 === "?") return true;
    try { copyText(new TextDecoder().decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)))); } catch (e) {}
    return true;
  });
  // ⌘C：不拦默认行为，浏览器会触发原生 copy 事件，下面的监听在事件里同步写剪贴板；只是不让 xterm 把按键发给程序。
  // Ctrl+Shift+C 不是浏览器的复制键（Chrome 里是审查元素），只能拦下来自己复制
  T.xterm.attachCustomKeyEventHandler(e => {
    if (e.type !== "keydown" || !T.xterm.hasSelection()) return true;
    if (e.metaKey && !e.ctrlKey && e.code === "KeyC") return false;
    if (e.ctrlKey && e.shiftKey && e.code === "KeyC") { e.preventDefault(); copyText(T.xterm.getSelection()); T.xterm.clearSelection(); return false; }
    return true;
  });
  document.addEventListener("copy", e => {
    if (!T.open || !T.xterm.hasSelection() || !$("#termPanel").contains(document.activeElement)) return;
    e.preventDefault(); e.stopImmediatePropagation();
    e.clipboardData.setData("text/plain", T.xterm.getSelection()); T.xterm.clearSelection(); toast("已复制");
  }, true);
  new ResizeObserver(() => { if (T.open && !T.home) try { T.fit.fit(); } catch (e) {} }).observe($("#term"));
  // 手机弹出输入法：iOS Safari 等不会缩小布局视口，按可见视口重设终端面板高度和位置，xterm 随之 refit
  const vv = window.visualViewport;
  if (vv) {
    const syncVV = () => {
      document.documentElement.style.setProperty("--vvh", `${vv.height}px`);
      document.documentElement.style.setProperty("--vvt", `${vv.offsetTop}px`);
      if (T.open) T.xterm.scrollToBottom();
    };
    vv.addEventListener("resize", syncVV); vv.addEventListener("scroll", syncVV); syncVV();
  }
  // Claude Code 全屏模式在备用屏幕里自己管理滚动（开启了鼠标跟踪），xterm 没有回滚历史。
  // 桌面滚轮会被 xterm 转成鼠标滚轮事件发过去；手机触摸滑动不会，这里把滑动换算成 SGR 滚轮事件。
  // 向右横滑等于按 Tab，用来采纳输入框里的灰色提示。手势方向在移动超过 10px 时判定一次，之后不再改变。
  // 长按 0.4 秒（期间没有滑动）选中一个词，不松手继续拖动扩大选区，松手弹出操作条。位置用 行×列数+列 的绝对格子表示
  const el = $("#term"); let tx = null, ty = null, x0 = 0, y0 = 0, axis = "", acc = 0;
  let pressT = 0, touching = false, lastTouch = 0, mouseAt = null;
  const bound = new Set();
  const LP = { on: false, lo: 0, hi: 0, blank: false, x: 0, y: 0 };
  const cellAt = (x, y) => {
    const r = el.querySelector(".xterm-screen").getBoundingClientRect(), { cols, rows } = T.xterm;
    const col = Math.max(0, Math.min(cols - 1, Math.floor((x - r.left) / (r.width / cols))));
    const row = Math.max(0, Math.min(rows - 1, Math.floor((y - r.top) / (r.height / rows))));
    return (row + T.xterm.buffer.active.viewportY) * cols + col;
  };
  const selectCells = (lo, hi) => T.xterm.select(lo % T.xterm.cols, Math.floor(lo / T.xterm.cols), hi - lo + 1);
  // 宽字符的后半格宽度是 0，算作词的一部分；制表符画的边框不算
  const isWord = (line, c) => {
    const cell = line.getCell(c); if (!cell) return false;
    const ch = cell.getChars();
    return cell.getWidth() === 0 || (ch !== "" && !/[\s─-╿]/.test(ch));
  };
  const startPress = () => {
    const n = T.xterm.cols, p = cellAt(x0, y0), row = Math.floor(p / n), line = T.xterm.buffer.active.getLine(row);
    let a = p % n, b = a;
    LP.on = true; LP.x = x0; LP.y = y0; LP.blank = !line || !isWord(line, a);
    if (!LP.blank) {
      while (a > 0 && isWord(line, a - 1)) a--;
      while (b < n - 1 && isWord(line, b + 1)) b++;
      selectCells(row * n + a, row * n + b);
    }
    LP.lo = row * n + a; LP.hi = row * n + b;
    if (navigator.vibrate) navigator.vibrate(10);
  };
  const endPress = () => {
    clearTimeout(pressT); touching = false; lastTouch = Date.now();
    if (!LP.on) return false;
    LP.on = false; tx = ty = null; axis = "";
    showSel(LP.x, LP.y);
    return true;
  };
  el.addEventListener("touchstart", e => {
    touching = true; lastTouch = Date.now(); clearTimeout(pressT); LP.on = false;
    if (e.touches.length === 1) { tx = x0 = e.touches[0].clientX; ty = y0 = e.touches[0].clientY; pressT = setTimeout(startPress, 400); } else tx = ty = null;
    axis = ""; acc = 0;
    // xterm 刷新时会替换屏幕上的节点，被替换的节点上后续触摸事件不再冒泡，所以直接监听手指按下的节点
    bound.add(e.target);
    e.target.addEventListener("touchmove", onMove, { passive: false });
    e.target.addEventListener("touchend", onEnd);
    e.target.addEventListener("touchcancel", onCancel);
  }, { capture: true, passive: true });
  const onMove = e => {
    if (LP.on) {
      e.preventDefault(); e.stopPropagation();
      const t = e.touches[0], c = cellAt(t.clientX, t.clientY), lo = Math.min(LP.lo, c), hi = Math.max(LP.hi, c);
      LP.x = t.clientX; LP.y = t.clientY;
      if (!LP.blank || lo !== hi) selectCells(lo, hi);
      return;
    }
    if (ty === null) return;
    const t = e.touches[0];
    tx = t.clientX;
    if (!axis) {
      const dx = t.clientX - x0, dy = t.clientY - y0;
      if (Math.hypot(dx, dy) < 10) return;
      axis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
      clearTimeout(pressT);
    }
    if (axis === "x") { e.preventDefault(); e.stopPropagation(); ty = t.clientY; return; }
    if (T.xterm.modes.mouseTrackingMode === "none") return;
    e.preventDefault(); e.stopPropagation();
    const r = el.querySelector(".xterm-screen").getBoundingClientRect();
    const ch = r.height / T.xterm.rows, step = Math.max(12, ch);
    acc += t.clientY - ty; ty = t.clientY;
    const col = Math.max(1, Math.min(T.xterm.cols, Math.ceil((t.clientX - r.left) / (r.width / T.xterm.cols))));
    const row = Math.max(1, Math.min(T.xterm.rows, Math.ceil((t.clientY - r.top) / ch)));
    let d = "";
    while (Math.abs(acc) >= step) { d += `\x1b[<${acc > 0 ? 64 : 65};${col};${row}M`; acc -= Math.sign(acc) * step; }
    if (d) termSend({ t: "i", d });
  };
  const unbind = e => {
    if (e.touches.length) return;
    for (const t of bound) { t.removeEventListener("touchmove", onMove); t.removeEventListener("touchend", onEnd); t.removeEventListener("touchcancel", onCancel); }
    bound.clear();
  };
  const onEnd = e => {
    unbind(e);
    if (endPress()) { e.preventDefault(); return; }  // 拦掉长按后补发的鼠标事件，否则 xterm 会清掉选区
    const dx = tx === null ? 0 : tx - x0, dy = ty === null ? 0 : ty - y0;
    if (axis === "x" && dx >= 60 && Math.abs(dx) > 2 * Math.abs(dy)) { termSend({ t: "i", d: "\t" }); toast("已采纳建议"); }
    tx = ty = null; axis = "";
  };
  const onCancel = e => { unbind(e); if (!endPress()) { tx = ty = null; axis = ""; } };
  // 桌面：xterm 原生选择（Shell 拖动、双击、Shift+拖动）松手自动复制。Claude Code 的普通拖动不产生 xterm 选区，不受影响
  el.addEventListener("mousedown", e => {
    // 有的浏览器在长按过程中或结束后仍补发 mousedown，不能让 xterm 收到
    if (LP.on || ($("#termSel").classList.contains("on") && Date.now() - lastTouch < 1000)) { e.preventDefault(); e.stopPropagation(); return; }
    mouseAt = e.button === 0 && Date.now() - lastTouch > 1000 ? [e.clientX, e.clientY] : null;
  }, true);
  document.addEventListener("mouseup", e => {
    if (!mouseAt) return;
    const moved = Math.hypot(e.clientX - mouseAt[0], e.clientY - mouseAt[1]) > 3; mouseAt = null;
    if ((moved || e.detail > 1) && T.xterm.hasSelection()) copyText(T.xterm.getSelection());
  }, true);  // 捕获阶段读选区：鼠标跟踪模式下松手事件会转发给程序，xterm 收到后立刻清掉选区
  // 右键：有选区复制，没有选区粘贴。手机长按触发的 contextmenu 只拦掉系统菜单
  el.addEventListener("contextmenu", e => {
    e.preventDefault(); e.stopPropagation();
    if (touching || Date.now() - lastTouch < 1500) return;
    if (T.xterm.hasSelection()) { copyText(T.xterm.getSelection()); T.xterm.clearSelection(); }
    else pasteClip().then(() => { if (!$("#termPasteBox").classList.contains("on")) T.xterm.focus(); });
  }, true);
}
// ---- 多会话标签 ----
function tabLabel(s, i) {
  if (s.kind === "home") return "⌂ 主页";
  if (s.kind === "edit") return `${s.ed.dirty ? "● " : "✎ "}${baseOf(s.ed.path)}`;
  const t =(s.title || "").replace(/^[^\p{L}\p{N}~/]+/u, "").trim();
  if (s.kind === "shell") return `$ ${t || "Shell"}`;
  return !t || t === "Claude Code" ? `会话 ${i + 1}` : t;
}
const curKind = () => T.ed ? "edit" : (T.list.find(s => s.sid === T.sid) || {}).kind || "claude";
const label = s => tabLabel(s, T.list.indexOf(s));
// HOME_KEY：停在主页时存在。"1" 表示没有会话，"live" 表示还有会话在运行（刷新后要连回去取列表）
const ORDER_KEY = "jarvis-term-order", HOME_KEY = "jarvis-term-home";
const HOME_ROW = { sid: "home", kind: "home", alive: true };
// HOME_OFF_KEY：主页被叉掉、不在列表里。主页显示时一定不是叉掉的状态（showHome 里保证）
const HOME_OFF_KEY = "jarvis-term-home-off";
try { T.homeOff = !!localStorage.getItem(HOME_OFF_KEY); } catch (e) {}
function setHomeOff(on) {
  T.homeOff = on;
  try { if (on) localStorage.setItem(HOME_OFF_KEY, "1"); else localStorage.removeItem(HOME_OFF_KEY); } catch (e) {}
}
function savedOrder() { try { return JSON.parse(localStorage.getItem(ORDER_KEY)) || []; } catch (e) { return []; } }
// 主页和会话同排一个列表，顺序只记在本浏览器；没排过的主页在最前，新会话在最后
function ordered() {
  const o = savedOrder();
  const pos = s => { const i = o.indexOf(s.sid); return i >= 0 ? i : s === HOME_ROW ? -1 : o.length; };
  return [...(T.homeOff ? [] : [HOME_ROW]), ...T.list, ...ED.tabs.map(edRow)].sort((a, b) => pos(a) - pos(b));
}
function saveOrder(sids) {
  if (T.homeOff) {  // 主页叉掉时不在列表里，保留它原来的位置
    const i = savedOrder().indexOf(HOME_ROW.sid);
    if (i >= 0) sids.splice(Math.min(i, sids.length), 0, HOME_ROW.sid);
  }
  try { localStorage.setItem(ORDER_KEY, JSON.stringify(sids)); } catch (e) {}
}
function renderTabs() {
  if (TR.last !== T.sid + T.home + !!T.ed) { TR.last = T.sid + T.home + !!T.ed; setTimeout(trSync, 0); }
  const cur = T.ed ? edRow(T.ed) : T.home ? HOME_ROW : T.list.find(s => s.sid === T.sid), rows = ordered(), box = $("#termRows");
  $("#termReopen").style.display = T.homeOff ? "" : "none";
  $("#termSwName").textContent = cur ? label(cur) : "…";
  $("#termSwN").textContent = T.list.length + ED.tabs.length > 1 ? T.list.length + ED.tabs.length : "";
  $("#termSw").title = cur ? cur.title || "" : "";
  if (T.dragging) return;
  // 标题随 Claude Code 状态频繁变化：列表结构没变就只更新文字，不重建，否则点击和拖动会被打断
  const sig = rows.map(s => s.sid).join();
  if (box.dataset.sig !== sig) {
    box.dataset.sig = sig;
    box.innerHTML = rows.map(s => `<div class="term-row" data-sid="${esc(s.sid)}"><span class="term-grip" tabindex="0" role="button" aria-label="拖动排序，或按上下方向键">⠿</span><button class="term-nm"></button>${s === HOME_ROW && rows.length === 1 ? "" : `<button class="term-x" data-close-sid="${esc(s.sid)}" aria-label="${s === HOME_ROW ? "关闭主页" : s.kind === "edit" ? "关闭这个文件" : "结束这个对话"}">×</button>`}</div>`).join("");
  }
  [...box.children].forEach((el, i) => {
    const s = rows[i], nm = el.querySelector(".term-nm"), t = label(s);
    el.classList.toggle("on", !!cur && s.sid === cur.sid); el.classList.toggle("dead", !s.alive);
    if (nm.textContent !== t) nm.textContent = t;
    nm.title = s.title || "";
  });
}
function toggleList(on) {
  $("#termList").classList.toggle("on", on);
  $("#termSw").setAttribute("aria-expanded", on ? "true" : "false");
  if (on) renderTabs();
}
const pathArg = (p, kind) => kind === "shell" ? `'${p.replace(/'/g, "'\\''")}' ` : `@${p} `;
function goHome() {
  if (T.ws) { const w = T.ws; T.ws = null; w.close(); }
  T.sid = ""; T.list = []; T.home = true; T.live = false; hideEditor();
  try { localStorage.setItem(HOME_KEY, "1"); } catch (e) {}
  termStatus("", ""); toggleList(false); showHome(); renderTabs();
}
function showHome() { if (T.homeOff) setHomeOff(false); $("#termPanel").classList.add("home"); histReload(); usageLoad(); trafficLoad(); }
// ---- 主页的用量：Claude 与 CLI /usage 同源（cc_usage.py），Codex 走 app-server（codex_usage.py），各自加载 ----
function usageReset(at) {  // ISO 字符串或 Unix 秒
  const d = new Date(typeof at === "number" ? at * 1000 : at), p = n => String(n).padStart(2, "0"), ms = d - Date.now();
  if (isNaN(d)) return "";
  if (ms < 864e5) { const h = Math.floor(ms / 36e5), m = Math.max(0, Math.round(ms % 36e5 / 6e4)); return `${h ? h + " 小时 " : ""}${m} 分钟后重置`; }
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())} 重置`;
}
async function usageFill(api, boxSel, atSel, extra) {
  const box = $(boxSel);
  try {
    const r = await fetch(api, { headers: { "X-Jarvis": "1" } });
    if (r.status === 404) throw new Error("用量接口未加载：需重启 jarvis-dashboard");
    const d = await r.json().catch(() => { throw new Error("读取用量失败：HTTP " + r.status); });
    if (d.error || !r.ok) throw new Error(d.error || "HTTP " + r.status);
    box.innerHTML = d.limits.map(l => { const pc = Math.max(0, Math.min(100, l.percent)), sev = pc >= 90 ? "hi" : pc >= 70 ? "mid" : "";
      return `<div class="th-u"><div class="th-u-top"><span>${esc(l.label)}</span><b>${pc}%</b></div><div class="th-bar ${sev}" role="progressbar" aria-label="${esc(l.label)}" aria-valuenow="${pc}" aria-valuemin="0" aria-valuemax="100"><i style="width:${pc}%"></i></div><small>${l.resets_at ? esc(usageReset(l.resets_at)) : ""}</small></div>`; }).join("")
      || `<div class="th-empty">没有用量数据</div>`;
    const t = new Date(d.fetched * 1000), p = n => String(n).padStart(2, "0");
    $(atSel).textContent = `${d.stale ? "（旧数据）" : ""}${p(t.getHours())}:${p(t.getMinutes())}${extra ? extra(d) : ""}`;
  } catch (e) { box.innerHTML = `<div class="th-empty">${esc(e.message)}</div>`; $(atSel).textContent = ""; }
}
function usageLoad() {
  usageFill("/api/cc-usage", "#termUsage", "#termUsageAt");
  usageFill("/api/codex-usage", "#termCodex", "#termCodexAt", d => {
    if (!d.free_resets) return "";
    const e = d.free_reset_expires && new Date(d.free_reset_expires * 1000), p = n => String(n).padStart(2, "0");
    return ` · 可免费重置 ${d.free_resets} 次${e ? `（${p(e.getMonth() + 1)}-${p(e.getDate())} 到期）` : ""}`;
  });
}
setInterval(() => { if (T.home && T.open && !document.hidden) { usageLoad(); trafficLoad(); } }, 120000);
// ---- 主页的流量：Dev Tunnel 账号额度 + Tailscale 累计收发（服务端 tunnel_usage.py）----
function fmtBytes(n) { const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; while (n >= 1000 && i < 4) { n /= 1000; i++; } return `${n.toFixed(i > 2 ? 2 : 0)} ${u[i]}`; }
async function trafficLoad() {
  if (!CFG.traffic) return;
  const box = $("#termTraffic");
  try {
    const r = await fetch("/api/tunnel-usage", { headers: { "X-Jarvis": "1" } });
    if (!r.ok) throw new Error("读取流量失败：HTTP " + r.status);
    const { devtunnel: v, tailscale: t } = await r.json();
    const card = (name, d, val, bar, note) => `<div class="th-u"><div class="th-u-top"><span>${name}</span><b>${d.error ? "—" : esc(val())}</b></div>${d.error ? "" : bar()}<small>${esc(d.error ? "读取失败：" + d.error : (d.stale ? "（旧数据）" : "") + note())}</small></div>`;
    const sev = v.percent >= 90 ? "hi" : v.percent >= 70 ? "mid" : "", w = Math.min(100, v.percent);
    const day = s => { const d = new Date(s * 1000), p = n => String(n).padStart(2, "0"); return `${p(d.getMonth() + 1)}-${p(d.getDate())}`; };
    box.innerHTML = card("Tailscale", t, () => fmtBytes(t.rx + t.tx), () => "", () => `${day(t.since)} 起 · 发 ${fmtBytes(t.tx)} · 收 ${fmtBytes(t.rx)} · 无限额`)
      + card("Dev Tunnel", v, () => v.percent + "%", () => `<div class="th-bar ${sev}" role="progressbar" aria-label="Dev Tunnel 流量" aria-valuenow="${w}" aria-valuemin="0" aria-valuemax="100"><i style="width:${w}%"></i></div>`, () => `${v.used} / ${v.limit} · ${usageReset(v.resets_at)}`);
  } catch (e) { box.innerHTML = `<div class="th-empty">${esc(e.message)}</div>`; }
}
// 叉掉主页：在主页上就切到相邻的会话，在会话里只把这一行拿掉
function closeHome() {
  if (!T.list.length && !ED.tabs.length) return;
  const rows = ordered(), i = rows.indexOf(HOME_ROW), next = rows[i + 1] || rows[i - 1];
  setHomeOff(true);
  if (T.home) { toggleList(false); showRow(next); } else renderTabs();
}
// 有会话时切到主页：只切换视图，连接和会话都保留，列表继续实时更新
function enterHome() {
  if (T.home) return;
  hideEditor();
  if (!T.list.length) { goHome(); return; }
  T.home = T.live = true;
  try { localStorage.setItem(HOME_KEY, "live"); } catch (e) {}
  toggleList(false); showHome(); renderTabs();
}
function leaveHome(kind) {
  if (!T.home) return;
  T.home = T.live = false; $("#termPanel").classList.remove("home");
  try { localStorage.removeItem(HOME_KEY); } catch (e) {}
  T.pending += T.homePaths.map(p => pathArg(p, kind)).join(""); T.homePaths = [];
  renderTabs();
}
function switchTerm(sid, kind = "claude", stay = false) {
  if (!stay) {
    leaveHome(kind);
    T.pending += T.homePaths.map(p => pathArg(p, kind)).join(""); T.homePaths = [];  // 在编辑器里上传的文件
    if (T.ed) {
      hideEditor(); renderTabs();
      if (sid === T.sid && T.ws) {  // 编辑器背后连着的就是这个会话：直接切回来
        if (T.pending && T.ws.readyState === 1) { termSend({ t: "i", d: T.pending }); T.pending = ""; }
        setTimeout(() => { try { T.fit.fit(); } catch (e) {} T.xterm && T.xterm.focus(); }, 0);
        return;
      }
    }
  }
  if (T.ws) { const w = T.ws; T.ws = null; w.close(); }
  T.newKind = kind;
  T.prevSid = T.sid; T.sid = sid; T.retry = 0;
  termConnect(); T.xterm && T.xterm.focus();
}
// ---- 空白页的过往会话：只用现有文件接口。标题取 transcript 开头的第一句话，读够就断开，结果缓存在本浏览器 ----
const HIST_DIR = CFG.hist || "";
const HIST_KEY = "jarvis-term-hist", HIST_HEAD = 262144, HIST_PAGE = 20, HIST_BATCH = 6;
const H = { files: null, rows: [], next: 0, busy: false, gen: 0, err: "" };
let histCache = {}; try { histCache = JSON.parse(localStorage.getItem(HIST_KEY)) || {}; } catch (e) {}
function histTitle(text) {
  let entry = "";
  for (const line of text.split("\n")) {
    let d; try { d = JSON.parse(line); } catch (e) { continue; }
    entry = entry || d.entrypoint || "";
    if (d.type !== "user" || d.isMeta || !d.message) continue;
    const c = d.message.content;
    const t = (typeof c === "string" ? c : Array.isArray(c) ? c.filter(x => x.type === "text").map(x => x.text).join(" ") : "").trim();
    const cmd = t.match(/<command-name>([^<]*)/);
    const title = cmd ? cmd[1] : t.startsWith("<") || t.startsWith("Caveat:") ? "" : t;
    if (title) return { t: title.replace(/\s+/g, " ").slice(0, 100), bg: entry === "sdk-cli" };  // sdk-cli 是早报等无人值守运行
  }
  return null;
}
async function histInfo(f) {
  const id = f.name.replace(/\.jsonl$/, "");
  if (histCache[id]) return { id, mtime: f.mtime, ...histCache[id] };
  const r = await fetch(`/api/fs/raw?path=${encodeURIComponent(`${HIST_DIR}/${f.name}`)}&token=${encodeURIComponent(TERM_TOKEN)}`);
  if (!r.ok) throw new Error("HTTP " + r.status);
  const reader = r.body.getReader(), chunks = []; let n = 0;
  while (n < HIST_HEAD) { const { done, value } = await reader.read(); if (done) break; chunks.push(value); n += value.length; }
  reader.cancel().catch(() => {});
  const info = histTitle(await new Blob(chunks).text());
  if (!info) return null;  // 还没有用户消息的不缓存，之后可能写进来
  histCache[id] = info;
  return { id, mtime: f.mtime, ...info };
}
function renderHist() {
  const fmt = t => { const d = new Date(t * 1000), p = n => String(n).padStart(2, "0"); return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`; };
  $("#termHist").innerHTML = H.rows.map(r => `<button class="th-row" data-resume="${esc(r.id)}" title="${esc(r.t)}"><span>${esc(r.t)}</span><time>${fmt(r.mtime)}</time></button>`).join("")
    || `<div class="th-empty">${H.err ? esc(H.err) : H.files ? "还没有过往会话" : "读取中…"}</div>`;
  $("#termHistMore").style.display = H.files && H.next < H.files.length ? "" : "none";
  $("#termHistMore").disabled = H.busy;
}
async function histMore() {
  if (H.busy) return;
  H.busy = true; H.err = ""; const gen = H.gen; renderHist();
  try {
    if (!H.files) {
      const r = await fetch(`/api/fs/list?path=${encodeURIComponent(HIST_DIR)}`, { headers: { "X-Jarvis": "1" } });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const { entries } = await r.json();
      if (gen !== H.gen) return;
      H.files = entries.filter(e => !e.dir && e.size && e.name.endsWith(".jsonl")).sort((a, b) => b.mtime - a.mtime);
    }
    let added = 0;
    while (added < HIST_PAGE && H.next < H.files.length) {
      const batch = H.files.slice(H.next, H.next + HIST_BATCH); H.next += HIST_BATCH;
      const got = (await Promise.all(batch.map(histInfo))).filter(r => r && !r.bg);
      if (gen !== H.gen) return;
      H.rows.push(...got); added += got.length; renderHist();
    }
    try { localStorage.setItem(HIST_KEY, JSON.stringify(histCache)); } catch (e) {}
  } catch (e) {
    if (gen === H.gen) H.err = `读取失败：${e.message}`;
  } finally {
    if (gen === H.gen) { H.busy = false; renderHist(); }
  }
}
function histReload() { H.gen++; H.files = null; H.rows = []; H.next = 0; H.busy = false; H.err = ""; histMore(); }
// Claude Code 启动时输入可能被吞：等输出安静 1 秒再发（最多等 15 秒）
function whenQuiet(fn) {
  const t0 = Date.now(); let tm = 0;
  const fire = () => { clearTimeout(tm); T.onOutput = null; fn(); };
  T.onOutput = () => { clearTimeout(tm); if (Date.now() - t0 > 15000) fire(); else tm = setTimeout(fire, 1000); };
  T.onOutput();
}
function termControl(m) {
  if (m.t === "hello") { T.sid = m.sid; try { localStorage.setItem("jarvis-term-sid", m.sid); } catch (e) {} renderTabs(); }
  else if (m.t === "list") { T.list = m.list; renderTabs(); }
  else if (m.t === "closed" && m.sid === T.sid) {
    const rows = ordered(), i = rows.findIndex(s => s.sid === m.sid), next = rows[i + 1] || rows[i - 1];
    T.list = T.list.filter(s => s.sid !== m.sid);
    if (T.ed) {  // 在编辑器里：不切走，后台改连到还在的会话（没有就断开）
      if (T.list.length) switchTerm(T.list[0].sid, T.list[0].kind, true); else bgDrop();
    } else if (!T.list.length) { if (ED.tabs.length && next && next.kind === "edit") { bgDrop(); showRow(next); } else goHome(); }
    else if (T.home || next === HOME_ROW) {  // 留在或切到主页，后台连到还在的会话，列表才能继续更新
      enterHome();
      const t = next && next !== HOME_ROW && next.kind !== "edit" ? next : T.list[0];
      switchTerm(t.sid, t.kind, true);
    } else showRow(next);
  }
  else if (m.t === "empty") { if (T.ed) bgDrop(); else goHome(); }
  else if (m.t === "full") { T.list = m.list; toast(`最多同时开 ${m.max} 个标签，先关掉一个`); switchTerm(T.prevSid); }
}
function termSend(o) { if (T.ws && T.ws.readyState === 1) T.ws.send(JSON.stringify(o)); }
function termConnect() {
  termStatus("", "连接中…");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/term?token=${encodeURIComponent(TERM_TOKEN)}&sid=${encodeURIComponent(T.sid)}${T.sid === "new" ? `&kind=${T.newKind}` : T.home || T.ed ? "&attach=1" : ""}`);
  ws.binaryType = "arraybuffer"; T.ws = ws;
  ws.onopen = () => {
    T.retry = 0; termStatus("ok", ""); T.xterm.reset();
    try { T.fit.fit(); } catch (e) {}
    termSend({ t: "r", c: T.xterm.cols, r: T.xterm.rows });
    if (T.pending) { const d = T.pending; T.pending = ""; setTimeout(() => termSend({ t: "i", d }), 400); }
    if (T.resume) {
      const id = T.resume; T.resume = "";
      whenQuiet(() => { termSend({ t: "i", d: `/resume ${id}` }); setTimeout(() => termSend({ t: "i", d: "\r" }), 200); });
    } else if (!T.home && !T.ed) sendCtx(400);
  };
  ws.onmessage = e => { if (T.ws !== ws) return; if (typeof e.data === "string") termControl(JSON.parse(e.data)); else { T.xterm.write(new Uint8Array(e.data)); if (T.onOutput) T.onOutput(); } };
  ws.onclose = () => {
    if (T.ws !== ws) return;
    T.ws = null; termStatus("bad", "已断开，正在重连…");
    setTimeout(() => { if (T.ws) return; if (T.ed ? T.sid : !T.home || T.live) termConnect(); }, Math.min(10000, 1000 * 2 ** T.retry++));
  };
}
async function openTerm(prefill = "") {
  try {
    const saved = localStorage.getItem(HOME_KEY);
    if (saved) T.home = true;
    if (saved === "live") T.live = true;
  } catch (e) {}
  if (T.home && prefill) { newTermTab("claude", prefill); return; }
  if (!prefill && !T.home && !T.ed && T.edResume) { const t = edTab(T.edResume); T.edResume = ""; if (t) showEditor(t); }
  $("#termPanel").classList.add("on"); T.open = true;
  if ($("#termPanel").classList.contains("tree")) ttEnsure();
  if (T.ed && !prefill) {
    if (!T.ws) ensureXterm().then(termConnect, () => {});  // 后台连上，列表里才有会话
    return;
  }
  if (T.ed) { sendToClaude(null, prefill); return; }
  if (T.home) {
    showHome(); renderTabs();
    if (T.live && !T.ws) { try { await ensureXterm(); termConnect(); } catch (e) { termStatus("bad", "终端组件加载失败"); } }
    return;
  }
  try { await ensureXterm(); } catch (e) { termStatus("bad", "终端组件加载失败（需要能访问 cdn.jsdelivr.net）"); return; }
  try { T.fit.fit(); } catch (e) {}
  if (prefill) { if (T.ws && T.ws.readyState === 1) termSend({ t: "i", d: prefill }); else T.pending = prefill; }
  if (!T.ws) termConnect(); else sendCtx(0);
  T.xterm.focus();
}
// 本页对应的文件（项目页 → 项目 md，结果页 → 结果文件），第一次打开时填进 Claude Code 输入框
// 同一浏览器标签里每个页面只填一次（刷新不重复填）
const CTX_KEY = "jarvis-term-ctx:" + location.pathname;
let ctxLeft = CFG.ctx ? `@${CFG.ctx} ` : "";
try { if (sessionStorage.getItem(CTX_KEY)) ctxLeft = ""; } catch (e) {}
function sendCtx(delay) {
  if (!ctxLeft) return;
  setTimeout(() => {
    if (!ctxLeft || !T.ws || T.ws.readyState !== 1 || curKind() === "shell") return;
    termSend({ t: "i", d: ctxLeft }); ctxLeft = "";
    try { sessionStorage.setItem(CTX_KEY, "1"); } catch (e) {}
  }, delay);
}
function closeTerm() { $("#termPanel").classList.remove("on"); T.open = false; }
// ---------- 上传：📎 / 拖拽 / 粘贴 → /api/upload（原始字节流，不限大小），完成后把 @路径 填进当前对话 ----------
const fmtSize = n => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MB` : `${(n / 1073741824).toFixed(2)} GB`;
const UP = { queue: [], busy: false };
const SKIP_FILES = /^(\.DS_Store|Thumbs\.db|desktop\.ini)$/i;
// items：File（单文件）或 { root, files: [{ file, rel }] }（文件夹，rel 是相对文件夹根的路径）
// opts.dest：上传到家目录下的这个文件夹（文件管理器用，完成后调 opts.done），不填则传到 uploads/ 并把路径填进终端
function uploadFiles(items, opts = {}) {
  items = [...items].filter(Boolean); if (!items.length) return;
  const toFolder = opts.dest != null;
  if (!toFolder && !T.open) openTerm();
  const box = opts.box || $("#termUp"); box.classList.add("on");
  for (const it of items) {
    const isDir = !(it instanceof File);
    if (isDir && !it.files.length) { toast(`文件夹「${it.root}」是空的`, true); continue; }
    // 粘贴的截图通常叫 image.png，加上时间戳便于区分
    const name = isDir ? it.root : /^image\.(png|jpe?g|gif|webp)$/i.test(it.name || "") || !it.name
      ? `paste-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "")}.${(it.type.split("/")[1] || "png").replace("jpeg", "jpg")}` : it.name;
    const files = isDir ? it.files : [{ file: it, rel: "" }];
    const total = files.reduce((n, f) => n + f.file.size, 0);
    const row = document.createElement("div"); row.className = "up-row";
    row.innerHTML = `<span class="nm"></span><span class="meta">等待中 · ${isDir ? files.length + " 个文件 · " : ""}${fmtSize(total)}</span><button title="取消">✕</button><div class="up-bar"><i></i></div>`;
    row.querySelector(".nm").textContent = isDir ? `📁 ${name}/` : name; row.title = name;
    box.appendChild(row);
    const job = { isDir, name, files, total, row, xhr: null, cancelled: false, dest: toFolder ? opts.dest : null, done: opts.done };
    row.querySelector("button").onclick = () => {
      job.cancelled = true;
      if (job.xhr) job.xhr.abort(); else { UP.queue = UP.queue.filter(j => j !== job); hideUpIfEmpty(row); }
    };
    UP.queue.push(job);
  }
  pumpUploads();
}
function hideUpIfEmpty(row) { const box = row.parentNode; row.remove(); if (box && !box.children.length) box.classList.remove("on"); }
// 发一个请求；body 为 File 时报告进度。返回 { status, json }，被取消/断网时 reject
function upReq(job, url, body, onprog) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest(); job.xhr = xhr;
    if (onprog) xhr.upload.onprogress = e => e.lengthComputable && onprog(e.loaded);
    xhr.onload = () => { job.xhr = null; let r = {}; try { r = JSON.parse(xhr.responseText); } catch (e) {} resolve({ status: xhr.status, r }); };
    xhr.onerror = () => { job.xhr = null; reject(new Error("网络中断")); };
    xhr.onabort = () => { job.xhr = null; reject(new Error("已取消")); };
    xhr.open("POST", url);
    xhr.setRequestHeader("X-Jarvis", "1");
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.send(body || null);
  });
}
async function pumpUploads() {
  if (UP.busy || !UP.queue.length) return;
  const job = UP.queue.shift(); UP.busy = true;
  const { row, files, total } = job, meta = row.querySelector(".meta"), bar = row.querySelector(".up-bar i");
  const finish = (ok, msg) => {
    UP.busy = false; row.classList.add(ok ? "done" : "bad"); meta.textContent = msg;
    row.querySelector("button").onclick = () => hideUpIfEmpty(row);
    row.querySelector("button").title = "移除";
    if (ok) setTimeout(() => hideUpIfEmpty(row), 4000);
    if (job.done) job.done();  // 失败也刷新一下目标文件夹（可能已传了一部分）
    pumpUploads();
  };
  const t0 = performance.now(); let done = 0;
  try {
    if (job.cancelled) throw new Error("已取消");
    let dir = "", path = "";
    if (job.dest != null) path = `~/${job.dest ? job.dest + "/" : ""}${job.isDir ? job.name + "/" : ""}`;
    else if (job.isDir) {
      const { status, r } = await upReq(job, `/api/upload/dir?name=${encodeURIComponent(job.name)}`);
      if (status !== 200 || !r.dir) throw new Error(r.error || "HTTP " + status);
      dir = r.dir; path = r.path + "/";
    }
    for (let i = 0; i < files.length; i++) {
      if (job.cancelled) throw new Error("已取消");
      const { file, rel } = files[i];
      const sub = rel.split("/").slice(0, -1).join("/");
      const q = `name=${encodeURIComponent(job.isDir ? file.name : job.name)}` + (job.dest != null
        ? `&dir=${encodeURIComponent(job.dest)}` + (job.isDir ? `&sub=${encodeURIComponent(sub ? job.name + "/" + sub : job.name)}` : "")
        : dir ? `&dir=${encodeURIComponent(sub ? dir + "/" + sub : dir)}` : "");
      const { status, r } = await upReq(job, job.dest != null ? `/api/fs/upload?${q}` : `/api/upload?${q}`, file, loaded => {
        const cur = done + loaded, pct = total ? cur / total * 100 : 100, sec = (performance.now() - t0) / 1000, rate = cur / Math.max(sec, .001);
        const eta = rate > 0 ? (total - cur) / rate : 0;
        bar.style.width = pct.toFixed(1) + "%";
        meta.textContent = `${job.isDir ? `${i + 1}/${files.length} · ` : ""}${pct.toFixed(0)}% · ${fmtSize(cur)} / ${fmtSize(total)} · ${fmtSize(rate)}/s${pct < 100 ? ` · 剩 ${eta < 60 ? Math.ceil(eta) + " 秒" : Math.ceil(eta / 60) + " 分"}` : " · 服务器保存中…"}`;
      });
      if (status !== 200 || !r.path) throw new Error(`${job.isDir ? rel + "：" : ""}${r.error || "HTTP " + status}`);
      if (!job.isDir) path = job.dest != null ? "~/" + r.path : r.path;
      done += file.size;
    }
    bar.style.width = "100%"; finish(true, `✓ ${path}${job.isDir ? `（${files.length} 个文件）` : ""}`);
    if (job.dest != null) return;
    if (T.home || T.ed) { T.homePaths.push(path); toast("已上传，切到会话时会带上路径"); return; }
    const d = pathArg(path, curKind());
    if (T.ws && T.ws.readyState === 1) termSend({ t: "i", d }); else T.pending += d;
    T.xterm && T.xterm.focus();
  } catch (e) {
    finish(false, e.message === "已取消" ? "已取消" : `失败：${e.message}`);
  }
}
// 文件夹选择框：webkitRelativePath = "根/子目录/文件"，按根分组
function dirsFromInput(fileList) {
  const groups = new Map();
  for (const f of fileList) {
    const parts = (f.webkitRelativePath || f.name).split("/"), root = parts.length > 1 ? parts[0] : "folder";
    if (SKIP_FILES.test(f.name)) continue;
    if (!groups.has(root)) groups.set(root, { root, files: [] });
    groups.get(root).files.push({ file: f, rel: parts.slice(1).join("/") || f.name });
  }
  return [...groups.values()];
}
// 拖拽：用 FileSystemEntry 递归读取文件夹（必须在 drop 事件里同步拿到 entry）
async function itemsFromDrop(dt) {
  const entries = [...(dt.items || [])].map(i => i.kind === "file" && i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  if (!entries.length || !entries.some(e => e.isDirectory)) return [...dt.files];
  const fileOf = e => new Promise((res, rej) => e.file(res, rej));
  const readAll = async dirEntry => {
    const reader = dirEntry.createReader(), out = [];
    for (;;) { const batch = await new Promise((res, rej) => reader.readEntries(res, rej)); if (!batch.length) return out; out.push(...batch); }
  };
  const walk = async (entry, prefix, acc) => {
    if (entry.isFile) { if (!SKIP_FILES.test(entry.name)) acc.push({ file: await fileOf(entry), rel: prefix + entry.name }); }
    else for (const ch of await readAll(entry)) await walk(ch, prefix + entry.name + "/", acc);
  };
  const out = [];
  for (const e of entries) {
    if (e.isFile) out.push(await fileOf(e));
    else { const acc = []; for (const ch of await readAll(e)) await walk(ch, "", acc); out.push({ root: e.name, files: acc }); }
  }
  return out;
}
const dropUpload = dt => { const p = itemsFromDrop(dt); p.then(uploadFiles, e => toast("读取拖入的文件夹失败：" + e.message, true)); };
$("#termUpBtn").addEventListener("click", () => $("#termFile").click());
$("#termDirBtn").addEventListener("click", () => $("#termDir").click());
$("#termFile").addEventListener("change", e => { uploadFiles(e.target.files); e.target.value = ""; });
$("#termDir").addEventListener("change", e => { uploadFiles(dirsFromInput(e.target.files)); e.target.value = ""; });
// 粘贴：剪贴板里有文件（截图、Finder 里复制的文件）就上传；纯文字照常交给 xterm
$("#term").addEventListener("paste", e => {
  const files = [...(e.clipboardData && e.clipboardData.files || [])];
  if (!files.length) return;
  e.preventDefault(); e.stopPropagation(); uploadFiles(files);
}, true);
(() => {
  const panel = $("#termPanel"); let depth = 0;
  const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  panel.addEventListener("dragenter", e => { if (!hasFiles(e)) return; e.preventDefault(); depth++; panel.classList.add("dragging"); });
  panel.addEventListener("dragover", e => { if (hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  panel.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; panel.classList.remove("dragging"); } });
  panel.addEventListener("drop", e => { if (!hasFiles(e)) return; e.preventDefault(); depth = 0; panel.classList.remove("dragging"); dropUpload(e.dataTransfer); });
  // 终端收起时把文件拖到页面上任意位置，也打开终端并上传
  document.addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
  document.addEventListener("drop", e => { if (hasFiles(e) && !panel.contains(e.target) && !e.target.closest(".fm")) { e.preventDefault(); dropUpload(e.dataTransfer); } });
})();
$("#jtFab").addEventListener("click", () => T.open ? closeTerm() : openTerm());
$("#termClose").addEventListener("click", closeTerm);
// 拖标题栏移动、拖四边 / 四角调整大小，位置和尺寸记在 localStorage；双击标题栏复位
(() => {
  const panel = $("#termPanel"), head = panel.querySelector(".term-h"), KEY = "jarvis-term-size";
  let g = null;  // {w, h, r, b}：宽高 + 距视口右/下边距
  const apply = () => {
    if (!g) return;
    g.w = Math.max(360, Math.min(g.w, innerWidth - 16)); g.h = Math.max(220, Math.min(g.h, innerHeight - 16));
    g.r = Math.max(8, Math.min(g.r, innerWidth - g.w - 8)); g.b = Math.max(8, Math.min(g.b, innerHeight - g.h - 8));
    Object.assign(panel.style, { width: g.w + "px", height: g.h + "px", right: g.r + "px", bottom: g.b + "px" });
  };
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(g)); } catch (e) {} };
  try { const v = JSON.parse(localStorage.getItem(KEY));
    if (Array.isArray(v)) g = { w: v[0], h: v[1], r: 20, b: 72 }; else if (v && v.w) g = v; apply(); } catch (e) {}
  addEventListener("resize", apply);
  const drag = (e, el, onMove) => {
    e.preventDefault(); el.setPointerCapture(e.pointerId);
    const r = panel.getBoundingClientRect(), x0 = e.clientX, y0 = e.clientY;
    const g0 = { w: r.width, h: r.height, r: innerWidth - r.right, b: innerHeight - r.bottom };
    document.body.classList.add("term-resizing");
    const move = ev => { g = onMove(g0, ev.clientX - x0, ev.clientY - y0); apply(); };
    const up = () => { el.removeEventListener("pointermove", move); document.body.classList.remove("term-resizing"); if (g) save(); };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up, { once: true }); el.addEventListener("pointercancel", up, { once: true });
  };
  panel.addEventListener("pointerdown", e => {
    const dir = e.target.dataset && e.target.dataset.rz; if (!dir) return;
    // 按边计算：只动被拖的那条边，另一侧保持不动；边界不出视口、尺寸不小于最小值
    drag(e, e.target, (g0, dx, dy) => {
      let L = innerWidth - g0.r - g0.w, R = innerWidth - g0.r, T = innerHeight - g0.b - g0.h, B = innerHeight - g0.b;
      if (dir.includes("l")) L = Math.max(8, Math.min(L + dx, R - 360));
      if (dir.includes("r")) R = Math.min(innerWidth - 8, Math.max(R + dx, L + 360));
      if (dir.includes("t")) T = Math.max(8, Math.min(T + dy, B - 220));
      if (dir.includes("b")) B = Math.min(innerHeight - 8, Math.max(B + dy, T + 220));
      return { w: R - L, h: B - T, r: innerWidth - R, b: innerHeight - B };
    });
  });
  head.addEventListener("pointerdown", e => {
    if (e.button !== 0 || e.target.closest("button") || panel.classList.contains("max")) return;
    drag(e, head, (g0, dx, dy) => ({ ...g0, r: g0.r - dx, b: g0.b - dy }));
  });
  head.addEventListener("dblclick", e => {
    if (e.target.closest("button")) return;
    g = null; panel.style.right = panel.style.bottom = ""; try { localStorage.removeItem(KEY); } catch (err) {}
    panel.style.width = panel.style.height = "";
  });
})();
$("#termMax").addEventListener("click", () => { $("#termPanel").classList.toggle("max"); setTimeout(() => { try { T.fit.fit(); } catch (e) {} }, 50); });
function newTermTab(kind, prefill = "") {
  if (prefill) T.pending = prefill;
  leaveHome(kind); hideEditor(); if (!T.open) { $("#termPanel").classList.add("on"); T.open = true; }
  ensureXterm().then(() => { try { T.fit.fit(); } catch (e) {} switchTerm("new", kind); }, () => termStatus("bad", "终端组件加载失败"));
  return true;
}
$("#termNew").addEventListener("click", () => newTermTab("claude"));
$("#termShell").addEventListener("click", () => newTermTab("shell"));
$("#termSw").addEventListener("click", () => toggleList(!$("#termList").classList.contains("on")));
$("#termReopen").addEventListener("click", () => { setHomeOff(false); enterHome(); });
(() => {
  const box = $("#termRows");
  box.addEventListener("click", e => {
    const x = e.target.closest("[data-close-sid]");
    if (x) {
      if (x.dataset.closeSid === HOME_ROW.sid) { closeHome(); return; }
      if (x.dataset.closeSid.startsWith("ed:")) { edClose(edTab(x.dataset.closeSid.slice(3))); return; }
      const s = T.list.find(s => s.sid === x.dataset.closeSid);
      if (confirm(s && s.kind === "shell" ? `关闭「${label(s)}」？（里面正在运行的命令会被结束）`
        : `结束「${s ? label(s) : "这个对话"}」？（之后可在「过往会话」里找回）`)) termSend({ t: "close", sid: x.dataset.closeSid });
      return;
    }
    const nm = e.target.closest(".term-nm"); if (!nm) return;
    const sid = nm.closest(".term-row").dataset.sid;
    toggleList(false);
    if (sid === HOME_ROW.sid) enterHome();
    else if (sid.startsWith("ed:")) showEditor(edTab(sid.slice(3)));
    else if (sid !== T.sid || T.home || T.ed) switchTerm(sid, (T.list.find(s => s.sid === sid) || {}).kind);
  });
  // 拖手柄排序。只移动其他行、不动被拖的行：把被拖元素移出文档会丢失指针捕获，手机上手势随即中断
  box.addEventListener("pointerdown", e => {
    const grip = e.target.closest(".term-grip"); if (!grip) return;
    e.preventDefault(); grip.setPointerCapture(e.pointerId);
    const row = grip.closest(".term-row"); T.dragging = true; row.classList.add("drag");
    const move = ev => {
      const all = [...box.children], others = all.filter(r => r !== row);
      let k = others.findIndex(r => { const b = r.getBoundingClientRect(); return ev.clientY < b.top + b.height / 2; });
      if (k < 0) k = others.length;
      if (k === all.indexOf(row)) return;
      others.slice(0, k).forEach(r => box.insertBefore(r, row));
      others.slice(k).forEach(r => box.appendChild(r));
    };
    const up = () => {
      grip.removeEventListener("pointermove", move); T.dragging = false; row.classList.remove("drag");
      saveOrder([...box.children].map(r => r.dataset.sid)); renderTabs();
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", up, { once: true }); grip.addEventListener("pointercancel", up, { once: true });
  });
  box.addEventListener("keydown", e => {
    if (e.key === "Escape") { toggleList(false); $("#termSw").focus(); return; }
    const grip = e.target.closest(".term-grip"); if (!grip || !/^Arrow(Up|Down)$/.test(e.key)) return;
    e.preventDefault();
    const sids = ordered().map(s => s.sid), sid = grip.closest(".term-row").dataset.sid, i = sids.indexOf(sid), j = i + (e.key === "ArrowUp" ? -1 : 1);
    if (j < 0 || j >= sids.length) return;
    [sids[i], sids[j]] = [sids[j], sids[i]]; saveOrder(sids); renderTabs();
    box.querySelector(`[data-sid="${CSS.escape(sid)}"] .term-grip`).focus();
  });
})();
$("#termHome").addEventListener("click", e => {
  const r = e.target.closest("[data-resume]");
  if (r) { T.resume = r.dataset.resume; newTermTab("claude"); return; }
  const b = e.target.closest("[data-home]"); if (!b) return;
  const act = b.dataset.home;
  if (act === "upload") $("#termUpBtn").click();
  else if (act === "files") setTree(true);
  else if (act === "trace") window.open("/trace", "_blank", "noopener");
  else newTermTab(act);
});
$("#termHistMore").addEventListener("click", histMore);
$("#termRestart").addEventListener("click", () => { if (T.ed) return; termSend({ t: "restart" }); T.xterm && T.xterm.focus(); });
// 手机 ⋯ 菜单：转发到对应的（被隐藏的）标题栏按钮
$("#termMore").addEventListener("click", e => { e.stopPropagation(); $("#termMenu").classList.toggle("on"); });
$("#termMenu").addEventListener("click", e => {
  const b = e.target.closest("[data-act]"); if (!b) return;
  $("#termMenu").classList.remove("on"); $("#" + b.dataset.act).click();
});
$("#termPaste").addEventListener("click", pasteClip);
$("#termSel").addEventListener("click", e => {
  const b = e.target.closest("[data-sel]"); if (!b) return;
  const act = b.dataset.sel;
  if (act === "copy") { copyText(T.selText, "浏览器拒绝写剪贴板"); hideSel(); }
  else if (act === "paste") pasteClip();
  else if (act === "all") { T.xterm.selectAll(); refreshSel(); }
  else hideSel();
});
$("#termPasteCancel").addEventListener("click", () => $("#termPasteBox").classList.remove("on"));
$("#termPasteSend").addEventListener("click", () => {
  const t = $("#termPasteText").value;
  $("#termPasteBox").classList.remove("on");
  if (t) T.xterm.paste(t);
});
document.addEventListener("pointerdown", e => {
  if ($("#termSel").classList.contains("on") && !e.target.closest("#termSel")) hideSel();
  if (!e.target.closest("#termMenu, #termMore")) $("#termMenu").classList.remove("on");
  if (!e.target.closest("#termList, #termSw")) toggleList(false);
});
// ---------- 目录树侧栏（🗂 展开 / 收起）+ 编辑器标签（与会话 / Shell 同级） ----------
const HOME_DIR = CFG.home || "", JARVIS_DIR = CFG.jarvis || "";
const JARVIS_REL = HOME_DIR && JARVIS_DIR.startsWith(HOME_DIR + "/") ? JARVIS_DIR.slice(HOME_DIR.length + 1) : "";
const joinP = (a, b) => a ? `${a}/${b}` : b;
const parentOf = p => p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "";
function baseOf(p) { return p.slice(p.lastIndexOf("/") + 1) || "~"; }
const shq = s => `'${s.replace(/'/g, "'\\''")}'`;
const rawUrl = (p, dl) => `/api/fs/raw?token=${encodeURIComponent(TERM_TOKEN)}&path=${encodeURIComponent(p)}${dl ? "&dl=1" : ""}`;
const absOf = p => HOME_DIR + (p ? "/" + p : "");
const claudePath = p => { const a = absOf(p); return JARVIS_DIR && a.startsWith(JARVIS_DIR + "/") ? a.slice(JARVIS_DIR.length + 1) : a; };
const isNarrow = () => innerWidth <= 860;
const iconOf = (name, dir, open) => dir ? (open ? "📂" : "📁") : /\.(png|jpe?g|gif|webp|svg|bmp|ico)$/i.test(name) ? "🖼" : /\.pdf$/i.test(name) ? "📕"
  : /\.(md|txt|tex|log)$/i.test(name) ? "📝" : /\.(py|js|ts|sh|json|ya?ml|toml|html|css|c|cpp|h|java|go|rs|r|sql|ipynb)$/i.test(name) ? "🧩" : /\.(zip|tar|gz|tgz|7z|rar)$/i.test(name) ? "🗜" : "📄";
async function fsApi(url, body) {
  const r = await fetch(url, body === undefined ? { headers: { "X-Jarvis": "1" } }
    : { method: "POST", headers: { "X-Jarvis": "1", "Content-Type": "application/json" }, body: JSON.stringify(body) });
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) { const err = new Error(j.error || `HTTP ${r.status}`); err.status = r.status; err.data = j; throw err; }
  return j;
}
// 当前在看哪一行（主页 / 会话 / 编辑器），统一入口
function showRow(s) {
  if (!s) goHome();
  else if (s.sid === HOME_ROW.sid) enterHome();
  else if (s.kind === "edit") showEditor(s.ed);
  else switchTerm(s.sid, s.kind);
}
// 后台连接没有会话可连了（全关了）：断开，留在编辑器里
function bgDrop() {
  if (T.ws) { const w = T.ws; T.ws = null; w.close(); }
  T.sid = ""; T.list = []; termStatus("", ""); renderTabs();
}
// ---- 轨迹侧栏（右侧）：嵌 /trace?embed=1，跟着当前会话走 ----
// 终端不告诉网页标签对应哪个 Claude 会话，只能拿标题和 /api/trace/live 的会话名对；对不上就让用户选，不猜
const TR = { on: false, w: 360, rows: [], pid: new Map(), cur: "", busy: false, timer: 0 };
const TR_KEY = "jarvis-term-trace";
try { const v = JSON.parse(localStorage.getItem(TR_KEY)) || {}; TR.on = !!v.on; TR.w = v.w || 360; } catch (e) {}
const trSave = () => { try { localStorage.setItem(TR_KEY, JSON.stringify({ on: TR.on, w: TR.w })); } catch (e) {} };
const trOpen = () => $("#termPanel").classList.contains("trace");
function trWidth() {
  const p = $("#termPanel"), left = p.classList.contains("tree") ? $("#termTree").offsetWidth : 0;
  $("#termTrace").style.width = Math.max(220, Math.min(TR.w, (p.offsetWidth || 1e4) - left - 280)) + "px";
}
function setTrace(on) {
  if (on && isNarrow()) setTree(false);
  if (!isNarrow()) { TR.on = on; trSave(); }  // 手机上是临时抽屉，不记住
  $("#termPanel").classList.toggle("trace", on);
  $("#termTraceBtn").setAttribute("aria-pressed", on ? "true" : "false");
  clearInterval(TR.timer);
  if (on) { trWidth(); trSync(); TR.timer = setInterval(() => { if (T.open && !document.hidden) trSync(); }, 4000); }
  else { $("#trBody").innerHTML = ""; TR.cur = ""; }
  setTimeout(() => { if (ED.cm && T.ed) ED.cm.refresh(); }, 0);
}
function trMatch(sid) {
  const name = s => (s.title || "").replace(/^[^\p{L}\p{N}~/]+/u, "").trim(), tabs = T.list.filter(s => s.kind === "claude" && s.alive);
  const hit = s => { const n = name(s), r = TR.rows.filter(x => x.name === n), same = tabs.filter(t => name(t) === n); return r.length === 1 && same.length === 1 ? r[0] : null; };
  const me = tabs.find(s => s.sid === sid); if (!me) return null;
  const got = new Map(tabs.map(s => [s.sid, hit(s) || TR.rows.find(x => x.pid === TR.pid.get(s.sid)) || null]));
  if (!got.get(sid)) {  // 只剩一个标签和一个会话没配上，那就是它
    const used = new Set([...got.values()].filter(Boolean).map(x => x.pid)), rest = TR.rows.filter(x => !used.has(x.pid));
    if (rest.length === 1 && [...got.values()].filter(x => !x).length === 1) got.set(sid, rest[0]);
  }
  const r = got.get(sid); if (r) TR.pid.set(sid, r.pid);  // 记 pid：标题变了、/clear 换了会话也还对得上
  return r;
}
function trMsg(key, html) { if (TR.cur !== key) { TR.cur = key; $("#trBody").innerHTML = html; } }
async function trSync() {
  if (!trOpen() || TR.busy) return;
  if (T.home && !T.ed) return trMsg("home", '<div class="tr-msg">切到一个会话，这里会显示它的轨迹</div>');
  const s = T.list.find(x => x.sid === T.sid);
  if (!s) return trMsg("none", '<div class="tr-msg">还没有连上会话</div>');
  if (s.kind === "shell") return trMsg("shell", '<div class="tr-msg">Shell 没有轨迹</div>');
  TR.busy = true;
  try { TR.rows = (await fsApi("/api/trace/live")).rows; } catch (e) { TR.busy = false; if (!$("#trBody iframe")) trMsg("err" + e.message, `<div class="tr-msg">读取失败：${esc(e.message)}</div>`); return; }
  TR.busy = false;
  if (!trOpen()) return;
  if (T.sid !== s.sid) return trSync();
  const r = trMatch(s.sid);
  if (!r) return trMsg("pick" + s.sid + TR.rows.map(x => x.pid + x.name).join(), `<div class="tr-msg">认不出当前标签是哪个会话，请选一下：</div>${TR.rows.map(x => `<button class="tr-pick" data-pid="${x.pid}">${esc(x.name || x.id.slice(0, 8))}</button>`).join("")}`);
  $("#trFull").href = "/trace?s=" + r.id;
  if (TR.cur === "id" + r.id) return;
  TR.cur = "id" + r.id;
  const f = $("#trBody iframe"), show = f && f.contentWindow && f.contentWindow.traceShow;
  if (show) show(r.id); else $("#trBody").innerHTML = `<iframe title="轨迹" src="/trace?embed=1&s=${r.id}"></iframe>`;
}
// ---- 目录树 ----
const TT = { on: false, root: JARVIS_REL, hidden: false, open: new Set(), dirs: new Map(), sel: "", w: 240 };
const TT_KEY = "jarvis-term-tree";
try { const v = JSON.parse(localStorage.getItem(TT_KEY)) || {};
  Object.assign(TT, { on: !!v.on, root: v.root ?? TT.root, hidden: !!v.hidden, w: v.w || 240, open: new Set(v.open || []) }); } catch (e) {}
const ttSave = () => { try { localStorage.setItem(TT_KEY, JSON.stringify({ on: TT.on, root: TT.root, hidden: TT.hidden, w: TT.w, open: [...TT.open] })); } catch (e) {} };
function setTree(on) {
  if (on && !T.open) openTerm();
  if (!isNarrow()) { TT.on = on; ttSave(); }  // 手机上是临时抽屉，不记住
  $("#termPanel").classList.toggle("tree", on);
  $("#termTreeBtn").setAttribute("aria-pressed", on ? "true" : "false");
  if (on && isNarrow() && trOpen()) setTrace(false);
  if (trOpen()) trWidth();
  if (on) ttEnsure();
  setTimeout(() => { if (ED.cm && T.ed) ED.cm.refresh(); }, 0);
}
function ttEnsure() {
  const sel = $("#ttRoot"), roots = [[JARVIS_REL, "Jarvis"], ...(JARVIS_REL.includes("/") ? [[parentOf(JARVIS_REL), "~/" + parentOf(JARVIS_REL)]] : []), ["", "~ 家目录"]];
  if (!roots.some(r => r[0] === TT.root)) roots.push([TT.root, "~/" + TT.root]);
  sel.innerHTML = roots.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join(""); sel.value = TT.root;
  $('[data-tt="hidden"]').classList.toggle("on", TT.hidden);
  if (!TT.dirs.has(TT.root)) { ttRender(); ttLoad(TT.root).then(ttRender); } else ttRender();
}
async function ttLoad(path) {
  try { TT.dirs.set(path, (await fsApi(`/api/fs/list?path=${encodeURIComponent(path)}`)).entries); }
  catch (e) { TT.dirs.set(path, { error: e.message }); }
}
async function ttReload() {
  const paths = new Set([TT.root, ...[...TT.open].filter(p => !TT.root || p.startsWith(TT.root + "/"))]);
  await Promise.all([...paths].map(ttLoad)); ttRender();
}
function ttEntry(p) { const ents = TT.dirs.get(parentOf(p)); return Array.isArray(ents) ? ents.find(e => e.name === baseOf(p)) : null; }
const ttIsDir = p => !p || p === TT.root || !!(ttEntry(p) || {}).dir;
const ttTargetDir = () => !TT.sel ? TT.root : ttIsDir(TT.sel) ? TT.sel : parentOf(TT.sel);
function ttRender() {
  if (!$("#termPanel").classList.contains("tree")) return;
  const out = [], cur = T.ed ? T.ed.path : "";
  const walk = (dir, depth) => {
    const ents = TT.dirs.get(dir);
    if (!ents) { out.push(`<div class="tt-empty" style="--d:${depth}">加载中…</div>`); return; }
    if (ents.error) { out.push(`<div class="tt-empty" style="--d:${depth}">⚠ ${esc(ents.error)}</div>`); return; }
    const list = ents.filter(e => TT.hidden || !e.name.startsWith("."));
    if (!list.length) out.push(`<div class="tt-empty" style="--d:${depth}">（空）</div>`);
    for (const e of list) {
      const p = joinP(dir, e.name), open = e.dir && TT.open.has(p);
      out.push(`<div class="tt-row${TT.sel === p ? " sel" : ""}${cur === p ? " cur" : ""}" style="--d:${depth}" data-fp="${esc(p)}" data-dir="${e.dir ? 1 : ""}" title="${esc(e.name)}${e.size != null ? " · " + fmtSize(e.size) : ""}${e.mtime ? " · " + new Date(e.mtime * 1000).toLocaleString() : ""}">`
        + `<span class="tw">${e.dir ? (open ? "▾" : "▸") : ""}</span><span class="ic">${iconOf(e.name, e.dir, open)}</span><span class="nm${e.name.startsWith(".") ? " hid" : ""}">${esc(e.name)}${e.link ? " ↪" : ""}</span>`
        + `<button class="tt-at" data-tt-at title="发给 Claude Code（@路径）" aria-label="发给 Claude Code">@</button><button class="tt-more" data-tt-more title="更多操作" aria-label="更多操作">⋯</button></div>`);
      if (open) walk(p, depth + 1);
    }
  };
  walk(TT.root, 0);
  $("#ttList").innerHTML = out.join("");
  ttSave();
}
async function ttToggleDir(p) {
  if (TT.open.has(p)) TT.open.delete(p); else { TT.open.add(p); if (!TT.dirs.has(p)) { ttRender(); await ttLoad(p); } }
  ttRender();
}
async function ttReveal(p) {
  if (TT.root && !p.startsWith(TT.root + "/")) TT.root = "";
  let d = TT.root;
  for (const seg of (TT.root ? p.slice(TT.root.length + 1) : p).split("/").slice(0, -1)) {
    d = joinP(d, seg); TT.open.add(d); if (!TT.dirs.has(d)) await ttLoad(d);
  }
  TT.sel = p; setTree(true);
  const row = $(`#ttList [data-fp="${CSS.escape(p)}"]`); if (row) row.scrollIntoView({ block: "nearest" });
}
async function ttNew(kind) {
  const dir = ttTargetDir(), name = prompt(`在 ~/${dir} 新建${kind === "dir" ? "文件夹" : "文件"}，名称：`); if (!name) return;
  try {
    const r = await fsApi("/api/fs/create", { dir, name: name.trim(), kind });
    TT.open.add(dir); await ttLoad(dir); TT.sel = r.path; ttRender();
    if (kind !== "dir") openEditor(r.path);
  } catch (e) { toast(e.message, true); }
}
async function ttRename(p) {
  const name = prompt("重命名为：", baseOf(p)); if (!name || name === baseOf(p)) return;
  try {
    const r = await fsApi("/api/fs/rename", { path: p, name: name.trim() }), mv = x => x === p || x.startsWith(p + "/") ? r.path + x.slice(p.length) : x;
    for (const t of ED.tabs) t.path = mv(t.path);
    TT.open = new Set([...TT.open].map(mv)); TT.sel = r.path;
    await ttLoad(parentOf(p)); ttRender(); edSave(); renderTabs(); if (T.ed) edShow();
  } catch (e) { toast(e.message, true); }
}
async function ttTrash(p) {
  if (!confirm(`把「~/${p}」${ttIsDir(p) ? "（整个文件夹）" : ""}移到回收站？`)) return;
  try {
    await fsApi("/api/fs/trash", { path: p });
    for (const t of ED.tabs.filter(t => t.path === p || t.path.startsWith(p + "/"))) { t.dirty = false; edClose(t); }
    if (TT.sel === p) TT.sel = parentOf(p);
    await ttLoad(parentOf(p)); ttRender(); toast("已移到回收站");
  } catch (e) { toast(e.message, true); }
}
const shellHere = p => newTermTab("shell", `cd ${shq(absOf(ttIsDir(p) ? p : parentOf(p)))}\r`);
function ttUpload(items, dir) {
  uploadFiles(items, { dest: dir, done: async () => { TT.open.add(dir); await ttLoad(dir); ttRender(); } });
}
function ttCloseMenu() { const m = $("#ttMenu"); if (m) m.remove(); }
function ttMenu(p, x, y) {
  ttCloseMenu();
  const dir = ttIsDir(p), m = document.createElement("div"); m.className = "tt-menu"; m.id = "ttMenu";
  m.innerHTML = (dir ? `<button data-m="newfile">新建文件</button><button data-m="newdir">新建文件夹</button><button data-m="upload">上传文件到这里…</button><button data-m="uploaddir">上传文件夹到这里…</button><hr>`
      : `<button data-m="open">在编辑器中打开</button><button data-m="download">下载</button><hr>`)
    + `<button data-m="claude">发给 Claude Code（@路径）</button><button data-m="shell">在 Shell 中打开${dir ? "" : "所在文件夹"}</button><button data-m="copy">复制完整路径</button>`
    + (p ? `<hr><button data-m="rename">重命名…</button><button data-m="trash" class="bad">移到回收站</button>` : "");
  document.body.appendChild(m);
  const r = m.getBoundingClientRect();
  m.style.left = Math.max(4, Math.min(x, innerWidth - r.width - 4)) + "px"; m.style.top = Math.max(4, Math.min(y, innerHeight - r.height - 4)) + "px";
  m.addEventListener("click", e => {
    const a = e.target.closest("[data-m]"); if (!a) return; ttCloseMenu();
    TT.sel = p; ttRender();
    ({ newfile: () => ttNew("file"), newdir: () => ttNew("dir"), upload: () => $("#ttFile").click(), uploaddir: () => $("#ttDir").click(),
       open: () => openEditor(p), download: () => { location.href = rawUrl(p, 1); }, rename: () => ttRename(p), trash: () => ttTrash(p),
       claude: () => sendToClaude(p), shell: () => shellHere(p), copy: () => copyText(absOf(p), "复制失败") })[a.dataset.m]();
  });
}
// ---- 编辑器标签 ----
const CM_CDN = "https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16";
const CM_MODES = ["markdown", "python", "javascript", "shell", "yaml", "css", "xml", "htmlmixed", "stex", "clike", "toml", "sql", "r", "go", "rust"];
function modeOf(name) {
  const ext = (name.match(/\.([^.]+)$/) || [, ""])[1].toLowerCase();
  return { md: "markdown", py: "python", js: "javascript", mjs: "javascript", json: { name: "javascript", json: true }, ts: "text/typescript", tsx: "text/typescript-jsx",
    sh: "shell", bash: "shell", zsh: "shell", yml: "yaml", yaml: "yaml", css: "css", html: "htmlmixed", xml: "xml", svg: "xml", tex: "stex", bib: "stex",
    c: "text/x-csrc", h: "text/x-csrc", cpp: "text/x-c++src", hpp: "text/x-c++src", java: "text/x-java", toml: "toml", sql: "sql", r: "r", go: "go", rs: "rust",
    service: "toml", timer: "toml", ini: "toml", cfg: "toml", conf: "shell" }[ext] || (/^(\.?bashrc|\.?profile|\.?zshrc|Makefile)$/.test(name) ? "shell" : null);
}
// CodeMirror 只加载一次（主页的「文件」视图也通过 JarvisTerm.ensureCM 共用）
function ensureCM() {
  if (!ED.cmP) ED.cmP = (async () => {
    const css = href => { const l = document.createElement("link"); l.rel = "stylesheet"; l.href = href; document.head.appendChild(l); };
    css(`${CM_CDN}/theme/material-darker.min.css`);
    if (window.CodeMirror) return true;
    try {
      css(`${CM_CDN}/codemirror.min.css`); css(`${CM_CDN}/addon/dialog/dialog.min.css`);
      await loadScript(`${CM_CDN}/codemirror.min.js`);
      await loadScript(`${CM_CDN}/addon/mode/simple.min.js`);  // rust 等模式依赖它
      await Promise.all([...CM_MODES.map(m => `mode/${m}/${m}.min.js`), "addon/edit/matchbrackets.min.js", "addon/search/searchcursor.min.js", "addon/dialog/dialog.min.js", "addon/search/search.min.js"]
        .map(f => loadScript(`${CM_CDN}/${f}`).catch(() => {})));
      return true;
    } catch (e) { return false; }
  })();
  return ED.cmP;
}
function edRow(t) { return { sid: "ed:" + t.path, kind: "edit", alive: true, title: "~/" + t.path, ed: t }; }
function edTab(p) { return ED.tabs.find(t => t.path === p); }
function edSave() { try { localStorage.setItem(ED_KEY, JSON.stringify({ tabs: ED.tabs.map(t => t.path), cur: T.ed ? T.ed.path : "" })); } catch (e) {} }
async function openEditor(p) {
  let t = edTab(p);
  if (!t) { t = { path: p }; ED.tabs.push(t); }
  if (!T.open) { $("#termPanel").classList.add("on"); T.open = true; if (TT.on && !isNarrow()) setTree(true); }
  if (isNarrow()) setTree(false);
  await showEditor(t);
  if (!T.ws) ensureXterm().then(() => { if (!T.ws && T.ed) termConnect(); }, () => {});  // 后台连上，列表里才有会话
}
function hideEditor() {
  if (!T.ed) return;
  T.ed = null; $("#termPanel").classList.remove("edit"); edSave(); ttRender();
}
async function showEditor(t) {
  if (!t) return;
  if (T.home) { T.home = false; $("#termPanel").classList.remove("home"); try { localStorage.removeItem(HOME_KEY); } catch (e) {} }
  T.ed = t; $("#termPanel").classList.add("edit"); toggleList(false); edSave(); renderTabs(); ttRender();
  if (!t.info && !t.err) {
    $("#edPath").innerHTML = `<bdi>~/${esc(t.path)}</bdi>`; $("#edActs").innerHTML = "";
    if (ED.cm) ED.cm.getWrapperElement().remove();
    $("#edBody").innerHTML = `<div class="ed-msg">读取中…</div>`;
    await edLoad(t);
    if (T.ed !== t) return;
  } else edCheckFresh(t);
  edShow();
}
async function edLoad(t) {
  t.err = "";
  try {
    const info = await fsApi(`/api/fs/read?path=${encodeURIComponent(t.path)}`);
    t.info = info; t.hash = info.hash; t.dirty = false;
    if (info.kind === "text") {
      if (await ensureCM()) { t.doc = CodeMirror.Doc(info.content, modeOf(baseOf(t.path))); t.clean = t.doc.changeGeneration(); t.doc.on("change", () => edDirty(t)); }
      else t.text = info.content;
    }
  } catch (e) { t.err = e.message; }
}
function edDirty(t) {
  const d = t.doc ? !t.doc.isClean(t.clean) : t.text !== t.info.content;
  if (d !== t.dirty) { t.dirty = d; renderTabs(); }
}
async function edCheckFresh(t) {  // 切回来时若磁盘上的版本变了且本地没改，就静默更新
  if (!t.info || t.info.kind !== "text" || t.dirty) return;
  try {
    const info = await fsApi(`/api/fs/read?path=${encodeURIComponent(t.path)}`);
    if (info.hash !== t.hash && !t.dirty && info.kind === "text") {
      t.info = info; t.hash = info.hash;
      if (t.doc) { const c = t.doc.getCursor(); t.doc.setValue(info.content); t.doc.setCursor(c); t.clean = t.doc.changeGeneration(); t.dirty = false; } else t.text = info.content;
      if (T.ed === t) edShow(); toast("已载入磁盘上的新版本");
    }
  } catch (e) {}
}
function edShow() {
  const t = T.ed; if (!t) return;
  const body = $("#edBody"), name = baseOf(t.path), k = t.info && t.info.kind;
  $("#edPath").innerHTML = `<bdi>~/${esc(t.path)}${k === "text" && !t.info.writable ? "（只读）" : ""}</bdi>`;
  $("#edActs").innerHTML = (k === "text" ? `<button data-ed="save" title="保存（Ctrl/⌘+S）">💾 保存</button>` : "")
    + `<button data-ed="claude" title="把 @路径 发给 Claude Code">✦ @</button><button data-ed="reveal" title="在目录树中显示">🗂</button>`
    + (t.info ? `<button data-ed="download" title="下载">⬇</button>` : "");
  if (k === "text" && t.doc) {
    const wrap = /\.(md|txt|tex|log)$/i.test(name);
    if (!ED.cm) {
      body.innerHTML = "";
      ED.cm = CodeMirror(body, { theme: "material-darker", lineNumbers: true, matchBrackets: true, indentUnit: 4, tabSize: 4,
        extraKeys: { Tab: cm => cm.somethingSelected() ? cm.indentSelection("add") : cm.replaceSelection(" ".repeat(cm.getOption("indentUnit"))),
          "Ctrl-S": () => edSaveCur(), "Cmd-S": () => edSaveCur() } });
    } else if (ED.cm.getWrapperElement().parentNode !== body) { body.innerHTML = ""; body.appendChild(ED.cm.getWrapperElement()); }
    if (ED.cm.getDoc() !== t.doc) ED.cm.swapDoc(t.doc);
    ED.cm.setOption("lineWrapping", wrap); ED.cm.setOption("readOnly", !t.info.writable);
    setTimeout(() => { ED.cm.refresh(); if (!isNarrow()) ED.cm.focus(); }, 0);
    return;
  }
  if (ED.cm) ED.cm.getWrapperElement().remove();
  if (t.err) body.innerHTML = `<div class="ed-msg">⚠ ${esc(t.err)}<br><button data-ed="retry">重试</button></div>`;
  else if (k === "text") {
    body.innerHTML = `<textarea class="ed-ta" spellcheck="false"${t.info.writable ? "" : " readonly"}></textarea>`;
    const ta = body.querySelector("textarea"); ta.value = t.text;
    ta.addEventListener("input", () => { t.text = ta.value; edDirty(t); });
  } else if (/^image\//.test(t.info.mime) && !/svg/.test(t.info.mime)) body.innerHTML = `<div class="ed-img"><img src="${rawUrl(t.path)}" alt="${esc(name)}"></div>`;
  else if (t.info.mime === "application/pdf") body.innerHTML = `<iframe src="${rawUrl(t.path)}" title="${esc(name)}"></iframe>`;
  else body.innerHTML = `<div class="ed-msg">${k === "large" ? "文本文件太大（>5 MB），不在这里编辑" : "二进制文件，无法预览"}<br>${esc(name)} · ${fmtSize(t.info.size)}<br><a href="${rawUrl(t.path, 1)}">下载</a></div>`;
}
async function edSaveCur() {
  const t = T.ed; if (!t || !t.info || t.info.kind !== "text") return;
  const content = t.doc ? t.doc.getValue() : t.text;
  try {
    const r = await fsApi("/api/fs/write", { path: t.path, content, base: t.hash });
    t.hash = r.hash; t.info.content = content; if (t.doc) t.clean = t.doc.changeGeneration(); t.dirty = false; renderTabs(); toast("已保存");
    if (TT.dirs.has(parentOf(t.path))) ttLoad(parentOf(t.path)).then(ttRender);
  } catch (e) {
    if (e.status === 409) {
      if (confirm(`${e.message}\n\n确定：用你的版本覆盖磁盘上的版本\n取消：保留编辑，不保存`)) { t.hash = e.data.hash; edSaveCur(); }
    } else toast(e.message, true);
  }
}
function edClose(t) {
  if (!t) return;
  if (t.dirty && !confirm(`「${baseOf(t.path)}」有未保存的修改，确定关闭？`)) return;
  const rows = ordered(), i = rows.findIndex(r => r.sid === "ed:" + t.path), next = rows[i + 1] || rows[i - 1];
  ED.tabs = ED.tabs.filter(x => x !== t);
  if (t.doc && ED.cm && ED.cm.getDoc() === t.doc) ED.cm.swapDoc(CodeMirror.Doc(""));
  if (T.ed === t) showRow(next); else { edSave(); renderTabs(); }
}
// 把 @路径（或任意文字）发给 Claude Code：优先当前 / 最近的 Claude 会话，没有就新开
function sendToClaude(p, text) {
  const d = text || `@${claudePath(p)} `;
  if (!T.open) { $("#termPanel").classList.add("on"); T.open = true; }
  if (!T.ed && !T.home && T.ws && T.ws.readyState === 1 && curKind() === "claude") { termSend({ t: "i", d }); T.xterm.focus(); return; }
  const cur = T.list.find(s => s.sid === T.sid), c = cur && cur.kind === "claude" ? cur : T.list.find(s => s.kind === "claude");
  if (!c) { newTermTab("claude", d); return; }
  T.pending += d;
  if (isNarrow()) setTree(false);
  ensureXterm().then(() => switchTerm(c.sid, "claude"), () => termStatus("bad", "终端组件加载失败"));
}
(() => {
  const list = $("#ttList");
  $("#termTree").style.width = TT.w + "px";
  if (TT.on && !isNarrow()) { $("#termPanel").classList.add("tree"); $("#termTreeBtn").setAttribute("aria-pressed", "true"); }
  $("#termTraceBtn").addEventListener("click", () => setTrace(!trOpen()));
  $("#trHide").addEventListener("click", () => setTrace(false));
  $("#trBody").addEventListener("click", e => { const b = e.target.closest("[data-pid]"); if (b) { TR.pid.set(T.sid, +b.dataset.pid); trSync(); } });
  if (CFG.trace && TR.on && !isNarrow()) setTrace(true);
  new ResizeObserver(() => { if (trOpen() && !isNarrow()) trWidth(); }).observe($("#termPanel"));
  $("#trRz").addEventListener("pointerdown", e => {
    e.preventDefault(); const el = e.currentTarget; el.setPointerCapture(e.pointerId);
    const x0 = e.clientX, w0 = $("#termTrace").offsetWidth;
    document.body.classList.add("term-resizing");
    const move = ev => { TR.w = Math.round(Math.max(220, w0 - ev.clientX + x0)); trWidth(); };
    const up = () => { el.removeEventListener("pointermove", move); document.body.classList.remove("term-resizing"); TR.w = $("#termTrace").offsetWidth; trSave(); if (ED.cm && T.ed) ED.cm.refresh(); };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up, { once: true }); el.addEventListener("pointercancel", up, { once: true });
  });
  $("#termTreeBtn").addEventListener("click", () => setTree(!$("#termPanel").classList.contains("tree")));
  $("#ttRoot").addEventListener("change", e => { TT.root = e.target.value; TT.sel = ""; ttEnsure(); });
  $("#termTree").addEventListener("click", e => {
    const b = e.target.closest("[data-tt]");
    if (b) {
      ({ newfile: () => ttNew("file"), newdir: () => ttNew("dir"), reload: ttReload, hide: () => setTree(false),
         hidden: () => { TT.hidden = !TT.hidden; b.classList.toggle("on", TT.hidden); ttRender(); } })[b.dataset.tt]();
      return;
    }
    const row = e.target.closest("[data-fp]");
    if (!row) { if (e.target === list) { TT.sel = ""; ttRender(); } return; }
    const p = row.dataset.fp;
    if (e.target.closest("[data-tt-more]")) { const r = e.target.getBoundingClientRect(); ttMenu(p, r.left, r.bottom + 2); return; }
    if (e.target.closest("[data-tt-at]")) { sendToClaude(p); return; }
    TT.sel = p;
    if (row.dataset.dir) ttToggleDir(p); else { ttRender(); openEditor(p); }
  });
  list.addEventListener("contextmenu", e => {
    e.preventDefault(); e.stopPropagation();
    const row = e.target.closest("[data-fp]"), p = row ? row.dataset.fp : TT.root;
    TT.sel = row ? p : ""; ttRender(); ttMenu(p, e.clientX, e.clientY);
  });
  document.addEventListener("click", e => { if (!e.target.closest("#ttMenu, [data-tt-more]")) ttCloseMenu(); }, true);
  list.addEventListener("scroll", ttCloseMenu);
  $("#ttFile").addEventListener("change", e => { ttUpload(e.target.files, ttTargetDir()); e.target.value = ""; });
  $("#ttDir").addEventListener("change", e => { ttUpload(dirsFromInput(e.target.files), ttTargetDir()); e.target.value = ""; });
  // 拖拽上传：落在哪个文件夹（或文件所在文件夹）就传到哪里，不进 uploads/
  let hot = null;
  const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  const clear = () => { if (hot) hot.classList.remove("drop"); hot = null; list.classList.remove("drop"); };
  list.addEventListener("dragenter", e => { if (hasFiles(e)) { e.preventDefault(); e.stopPropagation(); } });
  list.addEventListener("dragover", e => {
    if (!hasFiles(e)) return; e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = "copy";
    $("#termPanel").classList.remove("dragging");
    const row = e.target.closest("[data-fp]"), tgt = row && !row.dataset.dir ? list.querySelector(`[data-fp="${CSS.escape(parentOf(row.dataset.fp))}"]`) : row;
    if (hot !== tgt) { if (hot) hot.classList.remove("drop"); hot = tgt; if (hot) hot.classList.add("drop"); }
    list.classList.toggle("drop", !tgt);
  });
  list.addEventListener("dragleave", e => { if (!list.contains(e.relatedTarget)) clear(); });
  list.addEventListener("drop", e => {
    if (!hasFiles(e)) return; e.preventDefault(); e.stopPropagation(); clear();
    const row = e.target.closest("[data-fp]"), dir = !row ? TT.root : row.dataset.dir ? row.dataset.fp : parentOf(row.dataset.fp);
    itemsFromDrop(e.dataTransfer).then(items => ttUpload(items, dir), err => toast("读取拖入的文件失败：" + err.message, true));
  });
  // 拖动右边缘调宽度
  $("#ttRz").addEventListener("pointerdown", e => {
    e.preventDefault(); const el = e.currentTarget; el.setPointerCapture(e.pointerId);
    const x0 = e.clientX, w0 = $("#termTree").offsetWidth, max = () => $("#termPanel").offsetWidth - 280;
    document.body.classList.add("term-resizing");
    const move = ev => { TT.w = Math.round(Math.max(160, Math.min(w0 + ev.clientX - x0, max()))); $("#termTree").style.width = TT.w + "px"; };
    const up = () => { el.removeEventListener("pointermove", move); document.body.classList.remove("term-resizing"); ttSave(); if (ED.cm && T.ed) ED.cm.refresh(); };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up, { once: true }); el.addEventListener("pointercancel", up, { once: true });
  });
  $("#termEd").addEventListener("click", e => {
    const b = e.target.closest("[data-ed]"); if (!b || !T.ed) return;
    const t = T.ed;
    ({ save: edSaveCur, claude: () => sendToClaude(t.path), reveal: () => ttReveal(t.path), download: () => { location.href = rawUrl(t.path, 1); },
       retry: () => { t.err = ""; t.info = null; showEditor(t); } })[b.dataset.ed]();
  });
  $("#termEd").addEventListener("keydown", e => {  // 纯文本框（CodeMirror 没加载成功时）也支持 Ctrl/⌘+S
    if ((e.ctrlKey || e.metaKey) && e.key === "s" && !e.target.closest(".CodeMirror")) { e.preventDefault(); edSaveCur(); }
  });
  window.addEventListener("beforeunload", e => { if (ED.tabs.some(t => t.dirty)) { e.preventDefault(); e.returnValue = ""; } });
})();
window.JarvisTerm = { T, openTerm, closeTerm, newTermTab, switchTerm, curKind, uploadFiles, dirsFromInput, itemsFromDrop, ensureCM, openEditor, sendToClaude };
})();
