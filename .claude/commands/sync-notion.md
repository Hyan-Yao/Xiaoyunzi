---
description: 从 Notion 项目库导入/对比项目
---
运行 `python3 scripts/config.py notion.database_url` 取得 Notion 项目库地址；为空就提示我先在 `config.toml` 的 `[notion]` 里填写，然后停下。

1. 用 Notion MCP 工具读取该数据库的全部条目及其属性（状态、截止日期、优先级等）和页面正文要点。没有可用的 Notion 工具就直接告诉我。
2. 与本地 `projects/` 对比（按 frontmatter 中的 `notion_url` 匹配），分成三类列出：
   - Notion 有、本地没有 → 建议新建
   - 两边都有但不一致 → 列出差异，建议以哪边为准
   - 本地有、Notion 没有 → 仅提示
3. 我确认后再写入本地文件。不回写 Notion。
