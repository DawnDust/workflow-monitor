---
name: workflow-lifecycle
description: >-
  Use when starting, reporting, verifying, or finishing tasks in a Workflow
  Monitor repository, or when opening the standalone desktop Dashboard.
---

# Workflow Monitor 命令速查

- 上下文（仅在 `SessionStart` 未注入时）：`.\workflow-monitor.exe context --view brief --format markdown`
- 写前启动（工作区加 `--project <路径>`）：
  - `main`：`start --track stable --scope "..." --compact`
  - 探索：`start --track experiment --topic <slug> --scope "..." --compact`
- 进展与收尾：中途 `report --verify fast --compact`；完成 `end --compact`（关联篇章无改动默认 `reviewed-no-change`）；受阻 `end --result blocked --blocker "..." --next "..."`。
- 排障与看板：`context --view verification`、`task recover`、`Start-Process .\workflow-monitor.exe`。
