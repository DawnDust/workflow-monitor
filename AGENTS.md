# Agent 操作规范

<!-- project-maintenance-hooks:begin -->
## 项目维护生命周期

- 写操作用主目录 `.\workflow-monitor.exe`（工作区加 `--project <路径>`）。`SessionStart` 已注入上下文时勿重跑 `context --view brief`，否则先跑并按需读 `core_read_order`。
- 只读咨询不 `start`/`end`。首次写入前选轨道并 `start --compact`（`main` 用 `stable`，探索用 `research|experiment|sandbox --topic <slug>`，不明询问用户）。
- 代码批次后 `report --verify fast --compact`；完成时 `end --compact`（关联篇章无改动默认 `reviewed-no-change`），受阻用 `end --result blocked --blocker ... --next ...`。
- 资料入 `resources/`（`sparks/`、`plans/`、`tutorials/`）；程序与输出放 `program/`，不登记为资料。资料改动前查 `catalog folder index`，移动保原 `catalog ID`，失效用 `catalog reconcile`，保持 `check` 通过。
- 禁改 `events.jsonl`、SQLite、活动 sidecar；崩溃用 `task recover`。仅 `validated` 可准备 Squash PR；push、PR、合并、`task abandon`、`db rebuild`、升级须用户确认。
- 理论物理任务按需阅读 `maintenance/PHYSICS_RESEARCH_ROADMAP.md`（不是强制阶段、验收项或门禁）；理解结果按需读 `maintenance/RESEARCH_UNDERSTANDING_GUIDE.md`。

## 多工作树并行

- 探索在 `.worktrees/` 独立分支，每区至多一项未结束任务；续办用 `start --workflow <ID>`，恢复用 `task resume`。
- `status --all` 汇总并行，`conflict list/show` 查分歧；结论由用户确认。

## AI 代理简短调用

- 门禁查 `context --view verification`；复杂入参用 `--input-json -`；日常加 `--compact`。
- 插件在 `.agents/plugins/workflow-monitor/`；打开看板用 `Start-Process .\workflow-monitor.exe`。
<!-- project-maintenance-hooks:end -->

## 软件维护测试

- 代码修改批次后运行 `report --verify fast --compact`；已通过检查仅在新改动影响结果时重跑。
- `end` 自动补齐同指纹测试回执（软件改动要求 `fast/full`，`release` 要求 `fast/release`；纯文档走内置检查）。
- 不得删除现有测试场景；用 `python scripts/run_tests.py list` 查看清单。

## 资料登记与目录用途

- 灵感放 `resources/sparks/`，可执行方案放 `resources/plans/`，教程放 `resources/tutorials/`；程序与输出放 `program/`（Git 跟踪，不登记为资料）。
- 资料操作前查 `catalog folder index`，新目录先用 `catalog folder add` 登记；移动保留原 `catalog ID`，失效用 `catalog reconcile --apply`，输出导入显式指定 `--folder`（不自动建顶层 `outputs`），归属不明询问用户。
- 用 `depends_on`/`deliverable`（`catalog:ID` 或 `path:相对路径`）登记直接依赖与交付物；既有无关问题不阻断完成。受阻用 `end --result blocked --blocker ... --next ...`，失败保留活动任务，不默认 abandon。
