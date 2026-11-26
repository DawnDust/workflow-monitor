# Workflow Monitor 核心契约

1. 日常规范以 `AGENTS.md` 为唯一契约；本文件供人类及异常处理时按需查阅。只读咨询不 `start`；首次写入前 `start --compact`。
2. `main` 用 `--track stable`，探索用 `research|experiment|sandbox --topic <slug>`；不确定时询问用户。
3. 单批改动可直接 `start --compact` → `end --compact`（探索默认自动提交）；多批中途按需 `report --verify fast --compact`，受阻用 `end --result blocked --blocker ... --next ...`。
4. `end` 按软件指纹补齐门禁回执（软件改动 `fast/full`，`release` 为 `fast/release`；纯文档走内置检查）。
5. 关联篇章无改动时 `end` 默认 `reviewed-no-change`（不额外写冗余 `review.recorded`），有篇章事件记 `updated`；判断变化用 `report --stage-update ...` 或 `stage update --revision ... --summary ... --evidence ...`。
6. 资料操作首次或目录变动查 `catalog folder index`，移动保原 ID，失效用 `catalog reconcile`；程序与输出放 `program/`，不登记。
7. 禁改 `maintenance/events.jsonl`、SQLite、活动 sidecar；push、PR、合并、重建、升级、`task abandon` 须用户确认。
8. 组合启动、验证与按需审阅见 [AUTOMATION.md](AUTOMATION.md)（`review_interval_days` 默认 `0`）。
