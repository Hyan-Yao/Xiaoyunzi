---
description: 生成今天的工作计划（分步与我确认）
---
为今天（或 $ARGUMENTS 指定的日期）制定工作计划。严格按以下步骤，每步结束停下等我回复：

**第 1 步：现状**
- 读取 `projects/*.md`（跳过 `_template.md`）、`inbox.md`、最近一份 `daily/` 文件（看昨天未完成的事项）。
- 运行 `python3 scripts/check.py`（日期不是今天时加 `--date YYYY-MM-DD`），预警以脚本输出为准，不要手算。
- 有 Google Calendar 工具就读取当天所有日程（时区见 `python3 scripts/config.py assistant.timezone`，空则用系统时区）；没有就直接问我今天有哪些会。
- 启用了 Canvas（`python3 scripts/config.py canvas.enabled`）时运行 `python3 scripts/canvas.py`，读取课程作业截止、仍可补交的逾期作业和近期公告（作业截止视为硬截止）。
- 有 Gmail 工具时搜索过去 24 小时（周一查 72 小时）的邮件 `in:inbox -category:promotions -category:social`，挑出需要我回复或行动的邮件（最多 5 封）。
- 输出：今日会议列表 + 计算出的空闲时段（默认工作时间见 `python3 scripts/config.py assistant.work_hours`，除非我另行说明）+ 预警 + Canvas 课程待办（如启用）+ 待处理邮件（发件人 | 主题 | 需要做什么 | 关联项目）。
- 问我：日程是否有遗漏、今天有没有特殊安排。

**第 2 步：候选任务**
- 从各项目「下一步行动」、昨天顺延项、inbox、第 1 步的 Canvas 待办和待处理邮件中挑出候选，按 CLAUDE.md 的优先级规则排序。
- 表格列出：任务 | 项目 | 预计耗时 | 类型（深度/碎片）| 理由。
- 问我：增删或调整优先级。

**第 3 步：排进时间表**
- 按排程规则把确认的任务放进空闲时段，输出时间表。
- 问我：是否确认；是否需要在 Google Calendar 上创建对应的专注时间块（默认不创建）。

**第 4 步：落盘**
- 列出将要写入的内容：`daily/YYYY-MM-DD.md`（计划）、需要在日历上创建的时间块（如有）。
- 得到确认后再写入。
