---
name: multi-worktree-review
description: >-
  Use when resuming linked worktrees, checking parallel task status, closing
  completed workflows, or inspecting full history on demand.
---

# 多工作树命令速查

- 并行状态：`status --all` / `workflow list` / `workflow show <id>`（全量历史加 `--full`）；在 `.worktrees/<name>` 内自动识别当前工作树。
- 续办与挂起：`start --workflow <id> --scope "..." --compact`、`task pause` / `task resume`。
- 统一收尾：`workflow close <id> [--cleanup] [--confirmed] [--force]`（先预览清理，确认后加 `--confirmed`）。外部未纳管工作树也会在 `Workspaces` 与 `workflow list` 中显示。
