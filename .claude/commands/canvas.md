---
description: 查看 Canvas 课程待办（作业截止、可补交的逾期、公告）
---
运行 `python3 scripts/canvas.py $ARGUMENTS`（只读），基于输出：
- 按紧急程度列出需要我做的事：今天/明天截止 > 可补交的逾期 > 本周截止 > 公告中的行动项。
- 对需要整块时间的作业（项目、报告、考试/LockDown 测验）给出预计耗时和建议完成日期。
- 若某作业与某个 `projects/` 项目相关，指出来。
- 不写任何文件；如需把作业加入计划，提示我用 /today。
- 若参数是 `--sync`：只运行同步（更新 `projects/coursework.md` 的里程碑并自动 commit），报告结果即可。
