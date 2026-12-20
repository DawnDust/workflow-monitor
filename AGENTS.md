# Agent 操作规范

<!-- project-maintenance-hooks:begin -->
## 项目维护生命周期

- 写用主目录 `.\workflow-monitor.exe`（在 `.worktrees/<name>` 内自动识别，也可显式 `--project <路径>`）；本文件即日常契约，已注入上下文不重跑 `context --view brief`。
- 只读不 `start`/`end`；写前 `start --compact`（`main` 用 `stable`，并行探索 `experiment --topic <slug>`，不明询问用户）。
- 单批直用 `end --compact`（`pre-commit` 不再要求先 `report`，探索自动提交）；多批按需 `report --verify fast --compact`，受阻 `end --result blocked --blocker ... --next ...`。
- 资料放 `resources/`（预设 `plans/`、`notes/`、`sparks/`），`*_assets` 与图片扩展名自动忽略；程序放 `program/`，不登记为资料。首改资料查 `catalog folder index`，移动保 `catalog ID`，失效 `catalog reconcile` / `catalog acknowledge-missing <id>`。
- 禁改账本/SQLite/sidecar；崩溃 `task recover`。仅 `validated` 可 PR；push/合并/`task abandon`/`db rebuild`/升级须确认。

## 多工作树并行

- 并行探索在 `.worktrees/`，每区一任务；续办 `start --workflow <ID>`，恢复 `task resume`，收尾 `workflow close <ID> [--cleanup] [--confirmed] [--force]`（历史加 `--full`）。

## AI 代理简短调用

- 排查 `context --view verification`；看板 `Start-Process .\workflow-monitor.exe`。
<!-- project-maintenance-hooks:end -->

## 软件仓补充

- 不得删除现有测试场景；用 `python scripts/run_tests.py list` 查看清单。
