# Workflow Monitor 核心契约

日常契约以根目录 `AGENTS.md` 为唯一权威；本文件仅作人类速查与异常核对索引。

- **生命周期与验证**：详见 [AUTOMATION.md](AUTOMATION.md)（单批 `start --compact → end --compact`，多批 `report --verify fast --compact`；关联篇章无改动默认 `reviewed-no-change`；`review_interval_days` 默认 `0`）。
- **研究篇章与资料**：详见 [RESEARCH.md](RESEARCH.md)（`resources/` 与 `program/` 分离、`catalog folder index`、`catalog reconcile`）。
- **安装、恢复与交付**：详见 [OPERATIONS.md](OPERATIONS.md)（`task recover`、本地 EXE 升级与用户确认门禁）。
- **不可变约束**：禁止改写 `maintenance/events.jsonl`、SQLite 或活动 sidecar；push、PR、合并、重建、升级与 `task abandon` 须用户明确确认。
