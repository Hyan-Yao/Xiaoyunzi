---
name: 项目名称
status: active        # active / waiting / paused / done
priority: P2          # P1 / P2 / P3
deadline: YYYY-MM-DD  # 硬截止日期，没有则留空
weekly:               # 每周例行交付，如 Thu 组会; Mon 进度同步（英文星期缩写开头，分号分隔）
collaborators: []
notion_url:           # 来源 Notion 页面（如有）
compute:              # 集群作业归属，如 mycluster:exp_（主机:作业名前缀，分号分隔，见 scripts/hpc.py）
---

## 目标
一句话说明这个项目要达成什么。

## 里程碑
- [ ] YYYY-MM-DD 里程碑 1

## 下一步行动
- [ ] 具体可执行的动作（预计耗时，是否需要整块时间）

## 等待他人
- 谁：等什么（约定 YYYY-MM-DD）    ← 日期必须写，scripts/check.py 据此判断是否逾期

## 日志
- YYYY-MM-DD：发生了什么
