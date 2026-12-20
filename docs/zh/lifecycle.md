# 稳定维护与并行实验

Workflow Monitor 通过两条轨道将行为明确的稳定维护与存在不确定性的并行实验分开：`stable` 与 `experiment`。

## 稳定维护

文档、已知缺陷修复、常规重构和行为明确的改动使用 `stable` 轨道并留在 `main`。

## 并行实验

新理论、算法、架构或不确定行为使用 `experiment` 轨道并指定 `--topic <slug>`，在 `.worktrees/` 下的独立关联工作树中开展。每次实验记录分支、可选的假设/证据/结论以及处置状态。验证通过后可以准备 Squash PR，但合并必须等待用户明确批准。

## 典型生命周期

单次闭环（默认）：

1. 启动任务：`.\workflow-monitor.exe start --track stable --scope "..." --compact`（或 `--track experiment --topic <slug>`）。
2. 执行修改（在 `.worktrees/<name>` 目录内运行时会自动识别当前工作树，显式 `--project <路径>` 仍可覆盖）。
3. 一步收尾：`.\workflow-monitor.exe end --compact`。`pre-commit` 不再要求先执行 `report`。

较长的多批任务可在关键节点按需运行 `report --verify fast --compact`。若在 `.workflow-monitor/workflow.json` 配置了 `verification_commands`（及可选 `verification_inputs`），验证将按配置自动执行；`verification_commands` 为空时干净跳过。

程序崩溃不代表可以删除状态。应使用 `task recover` 恢复，或在说明原因后执行 `task abandon --reason "..."`。

## 灵感与资料

科研资料放在精简预设目录（`resources/plans/`、`resources/notes/`、`resources/sparks/`）或已登记自定义目录；程序代码与运行输出放在根目录 `program/`，不登记为资料。

Catalog 采用文档级索引，默认自动忽略 `*_assets`、`assets`、`__pycache__` 及常见图片扩展名（可通过 `workflow.json` 的 `catalog.ignore_dir_globs` 与 `catalog.ignore_extensions` 自定义）。`check` 实行分层检查：历史既有的缺失与未索引文档仅作非阻塞警告，已知缺失项可通过 `catalog acknowledge-missing <id> [--reason ...] [--clear]` 确认。

确实受阻时，使用 `end --result blocked --note <说明> --blocker <原因> --evidence <证据> --next <恢复条件>`；未完成的验证如实保存。修复通过命令追加事件，历史日志行不改写。
