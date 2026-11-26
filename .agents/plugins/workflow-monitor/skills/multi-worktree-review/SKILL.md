---
name: multi-worktree-review
description: >-
  Use when resuming linked worktrees, checking parallel task status or research
  conflicts, or inspecting full history on demand.
---

# 多工作树命令速查

- 并行状态：`status --all` / `workflow list` / `workflow show <id>`（全量历史加 `--full`）。
- 续办与挂起：`start --workflow <id> --scope "..." --compact`、`task pause` / `task resume`。
- 分歧核对：`conflict list`、`conflict show <id>`；内容取舍与合并须用户确认。
