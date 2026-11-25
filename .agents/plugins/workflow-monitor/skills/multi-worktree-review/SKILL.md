---
name: multi-worktree-review
description: >-
  Use when resuming linked worktrees, checking parallel task status or research
  conflicts, or checking change-based scientific reviews when hard issues arise.
---

# 多工作树并行与分歧处理

1. **续办与汇总**：
   - 查看所有工作区与任务：`status --all` 或 `context --all`。
   - 同一工作流续办任务：`start --workflow <workflow_id> --scope "..." --compact`。
   - 暂停/恢复任务：`task pause` / `task resume`。
2. **分歧与冲突**：运行 `conflict list` 与 `conflict show <id>` 核对版本证据；研究判断取舍与正式合并必须由用户确认。
3. **审阅按需处理**：仅在出现硬完整性问题或显式修订待审阅时，用 `review list` / `review show <object>` 查看变化并在 `report` 或 `end --compact` 提交。
