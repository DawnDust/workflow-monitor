# 自动填报与验证

日常使用 `start --compact → end --compact`；长任务中途按需 `report --verify fast --compact`。三个入口均支持 `--input-json <文件或 ->`（`-` 从标准输入读取 JSON）。

`start` 必填 `--scope`（`--kind` 默认 `code`，`--acceptance` 可选），按需传 `--track` 与 `--topic`。探索 `stage` 默认 `auto`：有活动篇章则关联，无活动篇章可直接无篇章启动，新建用 `--stage new --new-stage '{...}'`。

`end` 省略 `--result`/`--note`/`--attempt-state` 时默认 `completed` 与 `validated`（`hypothesis`/`evidence`/`conclusion` 均可选，仅沉淀理论结论时填写）。探索任务默认在干净归属路径上随 `pre-commit` 自动提交（`--git-commit never` 可禁用）。关联篇章且无修订时，`end` 自动将 `stage_review` 设为 `reviewed-no-change` 且不追加冗余 `review.recorded`；有篇章事件或显式 `--stage-review`/`--reviews` 时按需记录。

`end` 自动补齐 `verification_commands` 定义的本地测试回执；`--check-only` 只读检查门禁。失败时在 stderr 输出单行 JSON 回执及日志路径；恢复用 `task recover`。查询 `status --all`、`workflow list/show`、`conflict list`、`version --compact` 默认输出精简视图，查全量历史加 `--full`。周期提醒默认关闭（`review_interval_days` 默认 `0`），按需通过 `review list/show` 处理硬完整性问题或显式修订。
