---
name: workflow-lifecycle
description: >-
  Use when starting, reporting, verifying, or finishing tasks in a Workflow
  Monitor repository, or when opening the standalone desktop Dashboard.
---

# Workflow Monitor 任务生命周期

1. `SessionStart` 未注入上下文时先运行 `.\workflow-monitor.exe context --view brief --format markdown`。
2. **只读咨询与审查**不运行 `start`/`end`。
3. **首次写入前**运行 `start --compact`（工作区加 `--project <路径>`）：
   - 稳定维护（`main`）：`start --track stable --scope "..." --compact`
   - 探索/实验：`start --track experiment --topic <slug> --scope "..." --compact`（不明轨道询问用户）
4. 单批小改动直接 `end --compact`（探索默认自动提交，关联篇章无改动默认 `reviewed-no-change`）；多批中途按需 `report --verify fast --compact`。
5. 异常中断用 `task recover`；受阻用 `end --result blocked --blocker ... --next ...`；报错排查用 `context --view verification`。`task abandon`、`git push` 或合并须用户确认。
6. 打开只读桌面看板：`Start-Process .\workflow-monitor.exe`。
