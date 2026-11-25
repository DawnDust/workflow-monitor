---
name: workflow-lifecycle
description: >-
  Use when starting, reporting, verifying, or finishing tasks in a Workflow
  Monitor repository, or when opening the standalone desktop Dashboard.
---

# Workflow Monitor 任务生命周期

## 日常执行顺序

1. 若 `SessionStart` 未注入上下文，先读精简上下文：
   `.\workflow-monitor.exe context --view brief --format markdown`
2. **只读咨询与审查**不运行 `start` 或 `end`。
3. **首次写入前**运行 `start`（链接工作区加 `--project <worktree>`）：
   - 稳定维护（仅 `main`）：`start --track stable --scope "..." --compact`
   - 探索/实验/研究：`start --track experiment --topic <slug> --scope "..." --compact`
   - 无法确定轨道时在对话中询问用户。
4. 代码批次后运行 `report --verify fast --compact`；复杂填报用 `--input-json -`。
5. 结束前可查 `context --view verification`，随后运行 `end --compact`（关联篇章无改动自动默认 `reviewed-no-change`；有判断修订先 `stage update --revision ...`）。
6. 中断恢复用 `task recover`；受阻用 `end --result blocked --blocker ... --next ...`；`task abandon`、`git push` 或合并须用户确认。

## 查看独立桌面看板

- 运行 `Start-Process .\workflow-monitor.exe` 或双击打开 WebView2 只读看板（勿无参阻塞执行）。
