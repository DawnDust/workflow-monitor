---
name: workflow-lifecycle
description: >-
  Use when starting, reporting, verifying, or finishing tasks in a Workflow
  Monitor repository, or when opening the standalone desktop Dashboard.
---

# Workflow Monitor 命令速查

- 上下文（仅在 `SessionStart` 未注入时）：`.\workflow-monitor.exe context --view brief --format markdown`
- 写前启动（在 `.worktrees/<name>` 内自动识别，也可显式 `--project <路径>`）：
  - `main`：`start --track stable --scope "..." --compact`
  - 探索：`start --track experiment --topic <slug> --scope "..." --compact`
- 进展与收尾：单批直用 `end --compact`（`pre-commit` 不再要求先 `report`）；多批按需 `report --verify fast --compact`；受阻 `end --result blocked --blocker "..." --next "..."`。
- 验证配置：在 `workflow.json` 配置 `verification_commands` 与可选 `verification_inputs`（为空时干净跳过）。
- 排障与看板：`context --view verification`、`task recover`、`Start-Process .\workflow-monitor.exe`（4 页：`Overview`、`Workspaces`、`Resources`、`Settings`）。
