---
name: jarvis
description: 本项目管理系统的使用手册：数据文件格式、斜杠命令、脚本、网页工作台、早报邮件、可选集成、常驻服务与排障。当用户问怎么用、要维护或调试系统本身，或不确定某个功能在哪里时使用。
---

# 使用手册

行为规则以 `CLAUDE.md` 为准，这里只讲「怎么用、在哪里、坏了怎么修」。

## 数据格式
`projects/<id>.md` = frontmatter + 五个小节（目标、里程碑、下一步行动、等待他人、日志）。
- `status`：active / waiting / paused / done；`priority`：P1 / P2 / P3；`deadline`：YYYY-MM-DD。
- `weekly: Thu 组会; Mon 进度同步`：英文星期缩写开头，分号分隔。
- 「等待他人」必须写 `（约定 YYYY-MM-DD）`，否则无法判断逾期。
- 可选：`pinned: true`（侧栏常驻）、`results: 目录`（展示页，见下）、`compute: 主机:作业名前缀`（集群作业归属）。
- 五个标准小节之外的 `## 小节` 会原样显示在工作台里。

## 斜杠命令
| 命令 | 用途 |
|---|---|
| `/today [日期]` | 分 4 步生成当天计划，确认后写 `daily/` |
| `/review` | 晚间复盘，更新项目 |
| `/weekly` | 周回顾与下周规划 |
| `/status` | 所有项目一览（只读） |
| `/add-project` | 对话式新建项目 |
| `/capture <内容>` | 记一条到 inbox |
| `/mail` | 扫 Gmail 找待跟进的事（需要 Google MCP） |
| `/canvas` | 课程待办（需要 `[canvas]`） |
| `/sync-notion` | 与 Notion 项目库对比（需要 Notion MCP） |

## 脚本
| 脚本 | 作用 |
|---|---|
| `config.py` | 读 `config.toml`；`config.py canvas.enabled` 查单项 |
| `check.py` | 预警和总览。`--brief`、`--date YYYY-MM-DD` |
| `done.py` | 本周完成了什么：对比本周一之前的 git 版本，找出新勾掉的条目和新日志。`--last-week`、`--json`、`--summarize` |
| `dashboard.py` | 生成离线快照 `dashboard.html` |
| `serve.py` | 工作台服务，默认 http://localhost:8765 |
| `term_server.py` / `term.py` | 网页终端的会话宿主；重启工作台不影响会话 |
| `filemgr.py` | 网页文件管理器后端（家目录范围） |
| `morning.py` | 早报；`--weekly` 周回顾；`--dry-run` 只打印 |
| `dl.py` | 生成限时下载链接 |
| `share.py` | 免登录公开分享（独立服务） |
| `trace.py` / `snapshot.py` | 轨迹页的解析与磁盘快照（见下） |
| `canvas.py` / `hpc.py` | Canvas / Slurm 只读查询 |
| `cc_usage.py` / `codex_usage.py` / `tunnel_usage.py` | 终端主页的用量显示 |

## 项目展示页
`/p/<id>` 显示项目属性、时间线和日志。frontmatter 写了 `results:` 时，读取该目录下的 `jarvis_summary.json`：
`{"project": "...", "generated": "...", "experiments": [{"title": "...", "status": "done", "summary": "...", "links": [...]}]}`。
目录里的 HTML/MD/图片/PDF 可从 `/p/<id>/files/<路径>` 打开。HTML 与工作台同源运行，只放自己信任的文件。

## 轨迹页
`/trace`（需要 `[trace] enabled = true`；`?s=<会话 id>` 直达）把 Claude Code 会话记录按「一条指令 → 读了什么 → 改了什么 → 是否违反规则」排好。只读，不调用模型。
- 命令行：`trace.py`（最近会话）、`trace.py <id 前缀>`、`trace.py --check-rules`。索引缓存 `logs/trace_index.json` 可随时删；改了解析或判定逻辑要把 `VERSION` 加 1。
- 读取程度：🟢 读全 / 🟡 部分 / 🔴 只有摘要、被截断或网页不到 10%。只能证明内容给它看过。
- 「📸 实际变了」来自 `snapshot.py`：`UserPromptSubmit` hook 记开始时间，`Stop` hook 在后台扫描 `[trace] roots`，找出期间变过的文件，和会话记录对比。只存文件名、大小、时间和指纹，放在 `logs/snaps/`；出错看其中的 `error.log`。开启后先跑一次 `snapshot.py scan` 建索引。
- 规则在 `scripts/trace_rules.toml`，每条带 `CLAUDE.md` 原文 `quote`；会话当时加载的 `CLAUDE.md` 没有这句就不检查。**改 `CLAUDE.md` 后运行 `trace.py --check-rules`**，对不上的规则会静默失效。
- 网页终端标题栏的 👣 在右侧打开当前会话的轨迹。

## 常驻服务
`./install.sh --systemd` 把 `deploy/` 的模板填好路径后装进 `~/.config/systemd/user/`。
```bash
systemctl --user status jarvis-dashboard
systemctl --user restart jarvis-dashboard      # 改了 config.toml 或脚本后
journalctl --user -u jarvis-morning -n 50
loginctl enable-linger "$USER"                 # 退出登录后继续运行
```
重启 `jarvis-term` 会结束所有网页终端会话，先告诉用户。

## 排障
| 现象 | 处理 |
|---|---|
| 工作台返回 403 Host not allowed | 把访问用的域名加进 `[web] allowed_hosts`，重启 |
| 看不到终端和「文件」 | `[terminal] enabled = true`，并启动 `term_server.py` |
| 网页编辑没有 git 记录、「本周完成」为空 | 设置 `git config user.name` / `user.email` |
| 早报没发出 | `morning.py --dry-run` 看生成是否正常，再查 `[mail]` |
