# 小允子（Xiaoyunzi）

用 Markdown 文件和 [Claude Code](https://claude.com/claude-code) 管理多个并行项目：每个项目一个文件，脚本负责算截止和逾期，Claude 负责和你一起排当天的计划，网页工作台负责查看和勾选。

*A personal project-management assistant built on Markdown files and Claude Code. Scripts compute deadlines and overdue items, Claude plans the day with you step by step, and a local web dashboard shows and edits everything. The UI, prompts, and docs are in Chinese. MIT licensed.*

![工作台首页（虚构示例数据）](docs/dashboard.png)

## 功能

- **项目文件**：`projects/*.md` 是唯一的数据来源，包含目标、里程碑、下一步、等待他人和日志。
- **预警**：临近截止、里程碑逾期、等待他人超期、项目 14 天没有进展。由 `check.py` 计算，不让模型算日期。
- **斜杠命令**：`/today` 排当天计划，`/review` 晚间复盘，`/weekly` 周回顾，另有 `/status`、`/add-project`、`/capture`。Claude 先列出改动，你确认后才写文件。
- **网页工作台**：看板、表格、时间线、项目展示页。网页上的每次编辑都会自动 `git commit`，可以回滚。
- **早报和周回顾邮件**：定时用只读权限运行 Claude，整理后发到你的邮箱。
- **网页终端和文件管理器**（默认关闭）：在浏览器里用 Claude Code 和 Shell，关掉网页后会话继续运行。
- **轨迹**（默认关闭）：每条指令让 Claude 读了什么、改了什么、有没有违反 `CLAUDE.md` 里的规则，并和磁盘上的实际变化核对。只读，不调用模型。
- **可选集成**（默认关闭）：Google 日历和 Gmail、Notion、Canvas 作业、Slurm 集群、免登录分享链接。

## 安装

需要 Python 3.11+、git 和已登录的 Claude Code。Python 部分只用标准库。目前只在 Linux 上测试过；定时邮件和常驻服务依赖 systemd。

```bash
git clone https://github.com/Hyan-Yao/Xiaoyunzi.git
cd Xiaoyunzi
./install.sh --demo          # 生成配置，放入 3 个虚构项目
python3 scripts/serve.py     # 打开 http://localhost:8765
```

另开一个终端，在同一目录运行 `claude`，输入 `/today`。

看完示例后删掉 `projects/demo-*.md`，用 `/add-project` 或网页上的「新建项目」添加自己的项目。

> [!IMPORTANT]
> 你的项目内容会提交进这个目录的 git 历史（「本周完成了什么」靠它计算）。`install.sh` 会把 `origin` 改名为 `upstream` 并禁止推送。需要备份时，请推到你自己的**私有**仓库，不要推到公开的 fork。

## 配置

所有个人配置都在 `config.toml`，由 `install.sh` 从 [`config.example.toml`](config.example.toml) 生成，不进 git。密码和令牌放在 `.secrets/`。改完配置后重启工作台。

| 想要 | 怎么做 |
|---|---|
| 早报邮件 | 填 `[mail]`，密码写进 `.secrets/smtp_password`，先用 `python3 scripts/morning.py --dry-run` 试跑 |
| 日历和 Gmail | 在 Claude Code 里配置名为 `google` 的 MCP 服务器，再设 `[google] enabled = true`。早报按 `mcp__google__get_events`、`mcp__google__search_gmail_messages` 等工具名放行，工具名不同时改 `scripts/morning.py` |
| Canvas 作业 | 填 `[canvas]` 的学校地址，令牌写进 `.secrets/canvas_token`。课程代码需要带 `2026Fall` 这样的学期前缀 |
| Slurm 集群 | 在 `[hpc] hosts` 里填 SSH 别名 |
| 轨迹页 | 设 `[trace] enabled = true`，打开 `/trace`；规则在 `scripts/trace_rules.toml` |
| 开机常驻和定时邮件 | `./install.sh --systemd` |

## 安全

工作台**没有登录功能**，只监听 `127.0.0.1`，并拒绝 `Host` 不在白名单里的请求。

- 不要把工作台端口直接暴露到公网。远程访问请用只有你自己设备的私有网络（如 Tailscale），再把域名加进 `[web] allowed_hosts`。
- 开启 `[terminal]` 后，能打开工作台的人就能以你的身份在这台机器上执行任何命令，也能读写你的家目录。
- 开启 `[trace]` 后，能打开工作台的人可以看到本机**所有** Claude Code 会话的内容，包括命令输出，不只是这个项目的。
- `results:` 目录里的 HTML 与工作台同源运行，只放自己信任的文件。
- 网页终端和编辑器从 jsDelivr、cdnjs 加载 xterm.js 和 CodeMirror。
- 使用 Claude 功能时，项目内容会发送给 Anthropic；启用邮件集成后，早报读到的邮件内容也会。
- 终端主页的 Claude 用量会读取本机的 Claude Code 登录令牌，查询一个没有公开文档的接口，这个接口随时可能失效。

## 目录

```
projects/   项目文件（_template.md 是格式说明）
daily/      每日计划和复盘
weekly/     周回顾
scripts/    体检、工作台、早报等脚本
.claude/    斜杠命令、会话启动 hook、使用手册 skill
deploy/     systemd 单元模板
CLAUDE.md   助理的行为规则，按自己的习惯改
```

更详细的用法和排障见 [`.claude/skills/jarvis/SKILL.md`](.claude/skills/jarvis/SKILL.md)，也可以直接在 Claude Code 里问。

## 测试

```bash
python3 -m unittest discover tests
```

## License

[MIT](LICENSE)
