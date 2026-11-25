# Workflow Monitor 核心契约

1. `SessionStart` 未注入上下文时先运行 `.\workflow-monitor.exe context --view brief --format markdown`；新会话、失忆或本文件变更时阅读本文件。只读咨询不 `start`，首次写入前 `start --compact`。
2. `main` 用 `--track stable`，探索用 `research|experiment|sandbox --topic <slug>`；不确定时询问用户。
3. 动态事实只记一次：`report` 一次填报进展与证据；短任务直接 `end --compact`，受阻用 `end --result blocked --blocker ... --next ...`。
4. 代码批次后运行 `report --verify fast --compact`；`end` 按软件指纹补齐门禁回执（软件改动 `fast/full`，`release` 为 `fast/release`；纯文档走内置检查）。
5. 关联篇章无改动时 `end` 默认 `reviewed-no-change`，有篇章事件记 `updated`；判断变化用 `stage update --revision ... --summary ... --evidence ...`。
6. 资料操作前查 `catalog folder index`，移动保原 ID，失效用 `catalog reconcile`；程序与输出放 `program/`，不登记。
7. 禁改 `maintenance/events.jsonl`、SQLite、活动 sidecar 或在 `main` 试改；push、PR、合并、重建、升级、`task abandon` 须用户确认。
8. 组合启动、验证与按变化审阅按需见 [AUTOMATION.md](AUTOMATION.md)（`review_interval_days` 默认 `0`）。
