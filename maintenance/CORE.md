# Workflow Monitor 核心契约

日常契约以根目录 `AGENTS.md` 为唯一权威；本文件仅作人类速查与异常核对索引。

- **生命周期与验证**：详见 [AUTOMATION.md](AUTOMATION.md)（单批 `start --compact → end --compact`，`pre-commit` 不再要求先 `report`；`workflow.json` 可配置 `verification_commands` 与 `verification_inputs`）。
- **探索与资料**：详见 [RESEARCH.md](RESEARCH.md)（`resources/` 预设 `plans/`、`notes/`、`sparks/` 与 `program/` 分离、`*_assets`/图片自动忽略、分层 `check`、`catalog acknowledge-missing`）。
- **安装、恢复与交付**：详见 [OPERATIONS.md](OPERATIONS.md)（`task recover`、统一 `workflow close`、本地 EXE 升级与用户确认门禁）。
- **不可变约束**：禁止改写 `maintenance/events.jsonl`、SQLite 或活动 sidecar；push、PR、合并、重建、升级与 `task abandon` 须用户明确确认。
