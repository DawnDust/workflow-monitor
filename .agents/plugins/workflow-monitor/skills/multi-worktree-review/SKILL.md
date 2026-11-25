---
name: multi-worktree-review
description: >-
  Use when resuming linked worktrees, checking parallel task status or research
  conflicts, or inspecting full history on demand.
---

# 多工作树并行与分歧处理

1. **汇总与续办**：`status --all` / `workflow list` 查看活跃工作区与冲突（查全部历史加 `--full`）；同一工作流续办用 `start --workflow <workflow_id> --scope "..." --compact`，暂停/恢复用 `task pause` / `task resume`。
2. **分歧确认**：用 `conflict list` 与 `conflict show <id>` 核对版本证据；判断取舍与正式合并须用户确认。
