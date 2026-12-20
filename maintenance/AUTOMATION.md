# 自动填报与验证

日常采用单次闭环 `start --compact → end --compact`（`pre-commit` 不再要求先执行 `report`）；长任务中途按需 `report --verify fast --compact`。三个入口均支持 `--input-json <文件或 ->`（`-` 从标准输入读取 JSON）。在 `.worktrees/<name>` 目录内运行命令时自动识别当前工作树（显式 `--project <路径>` 仍可覆盖）。

`start` 必填 `--scope`（`--kind` 默认 `code`，`--acceptance` 可选），按需传 `--track`（仅 `stable` 或 `experiment`）与 `--topic`。

`end` 省略 `--result`/`--note`/`--attempt-state` 时默认 `completed` 与 `validated`（`hypothesis`/`evidence`/`conclusion` 均可选）。探索任务默认在干净归属路径上随 `pre-commit` 自动提交（`--git-commit never` 可禁用）。

验证通过 `.workflow-monitor/workflow.json` 的 `verification_commands` 与可选 `verification_inputs` 配置；`verification_commands` 为空时干净跳过。`--check-only` 只读检查门禁；失败时在 stderr 输出单行 JSON 回执及日志路径；恢复用 `task recover`。查询 `status --all`、`workflow list/show`、`version --compact` 默认输出精简视图，查全量历史加 `--full`。
