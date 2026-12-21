# Changelog

## Unreleased

## 3.0.0 - 2026-12-21

- Slim core subsystems while preserving legacy replay compatibility: remove unused `stage`, `review`, `project`, `conflict`, `catalog link/unlink`, `--depends-on`, `--out-of-scope`, `--stage*`, and `--reviews` surfaces along with 7 unused modules and 6 superseded SQLite tables (`project_state`, `project_profile`, `stages`, `handoffs`, `explorations`, `catalog_relations`, and `attempts.stage_id`); accept all 14 `LEGACY_NOOP_EVENTS` on replay (`db rebuild`), narrow `start --track` to `stable`/`experiment`, and relax `--deliverable`.
- Streamline the Desktop Dashboard to 4 strictly read-only views (`overview`, `workspaces`, `resources`, `settings`) using `?mode=ro` SQLite connections with `db_needs_rebuild` banners, revision caching, allowlisted `open_folder()` navigation, promoted Catalog Registration Health with copyable fix commands, `external_worktrees` / `stale_worktree_dir` visibility in Workspaces, and Template 27 synced across `AGENTS.md`, skills, `maintenance/*.md`, and bilingual `docs/{en,zh}/*.md`.
- Improve catalog ergonomics, multi-worktree UX, and verification configurability: auto-ignore `*_assets`, `assets`, `__pycache__`, and image extensions (`catalog.ignore_dir_globs` / `catalog.ignore_extensions`); slim default preset directories to `plans/`, `notes/`, and `sparks/`; add `catalog acknowledge-missing <id>` with layered `check` / `pre-commit` / `end` gates; add CWD linked-worktree auto-detection and unified `workflow close <id> [--cleanup] [--confirmed] [--force]`; make `verification.py` configurable via `verification_commands` / `verification_inputs`.
- Harden task startup, hooks, and local Git handling: validate CLI arguments and preflight before reserving in `registry.sqlite3` with auto-release on failure prior to `task.started`; raise CLI `mutation_lock` timeout from `0.25s` to `4.0s`; add per-invocation `(size, mtime_ns)` fingerprint caching with a 2s racy guard; allow single-batch `pre-commit` without a prior `report`; report `relation=local` cleanly on no-remote repos; and refresh `session-start.ps1` cache checks and `pre-tool-guard.ps1` allow rules.
- Harden runtime executable delegation (short-circuit re-entry in delegated children, add `samefile` `OSError` fallback, isolate `stdin=DEVNULL` unless stdin is required, support relocated repository `current.json` pointers safely), add missing `DEVNULL`/timeout guards across `build_identity`/`updater`/`automatic_verification`, and automatically replace the root `workflow-monitor.exe` in place via retire-and-rollback during `update --from-exe` (cleaning up `runtime/retired/launcher-*.exe` on subsequent launches).
- Harden privacy scanning against false positives in LaTeX math strings (escaped LaTeX commands and math-context drive-like expressions) and SQL/non-secret placeholders (`?`, `%s`, `None`/`null`, `==`, `<redacted>`) while preserving real UNC/drive/POSIX paths and credential detection.
- Normalize UTF-8 text CRLF/LF line endings in build input fingerprinting (`build-input-content-v4`) with binary protection and legacy `v3` compatibility, and extend `.gitattributes` outside the managed block to cover all software repository text and binary build inputs cleanly.
- Support `exploration archive-validated --cleanup [--confirmed]` with safe disposable cache classification (`__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.pyc`/`*.pyo`, `.coverage*`, root `workflow-monitor.exe`) while keeping `.venv`, `build/`, `dist/`, `diagnostics-export/`, and user-ignored research outputs strictly protected.
- Allow read-only preview CLI commands (`catalog scan --dry-run`, `catalog ingest --dry-run`, `catalog bulk-update --dry-run`, and `privacy sanitize-events` without `--apply`) to execute without an active task, write lock, or side effects.

- Refactor the Desktop Dashboard to a strictly read-only, page-scoped architecture: slim `overview` payloads by ~85.8% (removing unused review payloads and duplicates), add a `settings` fast-path (1.7 KB / ~116 ms) with lazy-loaded raw events, and strip dead write-form action specs/JS/CSS bloat.
- Support unified single-clone parallel multi-worktree execution with automatic `.worktrees/` checkouts, conflict isolation, workflow lifecycle views, and clean stale-workflow closure.
- Add native Antigravity plugin hooks (`SessionStart` cached brief with camelCase/snake_case and `--project` fallback, plus hardened `PreToolUse` guardrails) and deduplicate AI guidance into Template 26 for minimal token overhead.
- Retire redundant CLI aliases (`state update`, `attempt update`, `archive-attempt`, legacy migration commands) and unused tables while preserving append-only `events.jsonl` replay, `.codex/` fallback, and local `--from-exe` + GitHub Release update checks.
- Slim the Windows single-file EXE (`workflow-monitor.exe`) from ~19.15 MB to ~11.39 MB (removing Tcl/Tk, `tzdata`, Win7/8 UCRT DLLs, and unused libraries/assets while preserving `pycparser`, `libssl`, and required WebView2 runtimes).
- Harden Windows write paths with transient `PermissionError` (`WinError 5/32/33`) retry/backoff on atomic replacements, lock publishing, and cleanup; make `snapshot()` honor `.gitignore`, prune `software_input_files()`/`files_under()`, short-circuit clean `reconcile_plan()`, and support recovering or abandoning interrupted `start` reservations without self-deadlock.
- Fail fast on concurrent same-track/same-worktree `start` with structured `PH-C200` / `PH-W100` receipts (avoiding global lock stalls and `starting` reservation leaks), enforce `DEVNULL` stdin and timeouts on child workflow/Git invocations, and fix Windows `ctypes` PID liveness checks and stale-lock deadline enforcement.
- Speed up the full test suite (982s -> ~315s, 77% branch coverage) via dynamic test-class sharding, seed copytrees, and in-process CLI persistence testing.
- Add an optional research understanding guide with managed installation and a Dashboard entry.
- Show archive and Git merge status independently in search, with separate filters and archived records hidden by default.
- Support verified local EXE upgrades with per-build caches, source comparison and explicit template conflict receipts.
- Bundle test build notes and fingerprint packaged guides; expose notes through CLI and About.
- Keep the Windows executable filename fixed as `workflow-monitor.exe`; identify local test builds in version metadata as `<version>-test.<YYYYMMDD>.<build-id>` and prevent test-channel builds from producing release manifests.
- Move programs out of resource tracking into a root `program/` directory and add a conflict-safe, audited migration from `resources/analysis/`.
- Add a successful exploration archive command after verified integration into main, and add a supported privacy migration workflow for uncommitted event additions.

## 2.1.0 - 2026-09-30

- Reconcile moved resources by unique SHA-256 matches while preserving catalog identity, metadata and relationships; ambiguous or unknown locations require explicit user action.
- Separate pre-existing unrelated catalog issues from task completion gates, with declared dependencies and deliverables, durable pending receipts and explicit blocked results.
- Add stable folder registration and a shared read-only folder index for AI placement rules and human navigation.
- Simplify Resources into a directory tree and direct-content list with optional details, bilingual labels and keyboard navigation.
- Add tutorials, translations and plans presets; retire the required top-level outputs directory while retaining nested outputs and legacy registrations.
- Preserve historical events and abandoned results; rebuild folder projections through existing database recovery and upgrade flows.

## 2.0.2 - 2026-09-19

- Redact personal email addresses, absolute local paths, and likely credentials before recording new public workflow events.
- Check newly staged lines and sensitive filenames before commits without blocking unchanged historical journal records.
- Prepare a controlled privacy migration for historical Git metadata and journal paths.

## 2.0.1 - 2026-09-16

- Reduced Codex workflow overhead with brief and verification context views, compact receipts, automatic task IDs, and fewer duplicate checkpoints.
- Added change-based review reminders for Research Chapters, explorations, and resources, with computed Dashboard status and durable complete-review records.
- Removed the Evidence Matrix page and its dedicated projection while keeping registered relationships and contradiction reminders in the Resources view.
- Refined project instructions and templates so routine maintenance reads only relevant guidance and retains the existing verification and authorization gates.

## 2.0.0 - 2026-08-23

- Added up to three deterministic, sourced Research Attention signals to AI Context and the read-only Dashboard Overview without adding persistence or model calls.
- Removed the retired Workbench registry, decision log, and route semantics.
- Added the low-friction `resources/sparks/` inspiration pool with optional catalog registration.
- Renamed research stages to Research Chapters throughout the product UI and documentation.
- Added evidence-backed chapter revisions, resumable interruption and temporary-closure pauses, and judgment-evolution timelines without changing the internal `stage` protocol.
- Upgraded the rebuildable maintenance projection to Event Schema v5.

## 1.7.0 - 2026-08-11

- Event Schema v4：任务 checkpoint、测试回执和阶段审阅成为权威事实，历史 v1-v3 事件原样兼容。
- Context、Dashboard、交接和阶段视图统一使用带字段来源的读模型投影。
- 增加按软件输入指纹判定的 fast/full/release 回执门禁，以及探索阶段建议和显式阶段审阅。
- 将静态规范拆分为 CORE、RESEARCH、OPERATIONS 与索引 README。
- 统一生命周期完成预检与 checkpoint 新鲜度，使 CLI、Context 和 Dashboard 使用同一门禁事实。
- 区分构建提交、构建输入指纹和具体构建，并为正式发行增加 SPDX SBOM、GitHub artifact attestation 与可选 Authenticode 元数据。
- 修复公共发布面测试未进入统一 fast/full/release 测试入口的问题。

## 1.6.1

- Added a bilingual About section to Settings with author attribution, canonical repository and manual links, application version, build commit, MIT License, issue reporting, and private vulnerability reporting.
- Kept external navigation user-initiated and preserved the local-only privacy boundary for project content and diagnostic data.

## 1.6.0

- Replaced the unrelated crafting-table icon with the original Workflow Beacon identity: three connected workflow nodes and a local status beacon, delivered as reproducible SVG, PNG, multi-size Windows ICO, favicon, wordmark, and social preview assets.
- Added a bottom-left Settings entry with Language, Explanations, and Advanced view sections; Simplified Chinese and English system text switches immediately and persists only in local WebView2 storage, while user content and recorded data remain unchanged.
- Added a concise bilingual public README, a bilingual MkDocs user and maintainer manual, an MIT license, community governance files, structured Issue/PR templates, documentation CI, Pages deployment, and dependency update configuration.
- Renamed public repository links from the legacy template address to `DawnDust/workflow-monitor` across downloads, updates, diagnostics, manifests, and support entry points.

- Web 工作台 2.3 为版本主线直接显示建立目标与最终判断，删除独立探索对比页，并让高级查看折叠在差量刷新时保持稳定。
- 资料页改为七类标准目录的导航与定位中心；WebView2 主窗口显示后会立即隐藏启动壳并在退出时清理。

- Web 工作台 2.2 修复解释折叠自动重开和中文搜索输入被后台刷新打断的问题，并增加任务、探索、决策和资料快捷筛选。
- 科研地图改为 v5-v19 主目标版本演进线，以聚合任务、探索和严格筛选的关键文件替代全量孤立节点。

- WebView2 现为唯一图形工作台；无参数 EXE 直接启动 Web，并移除 `dashboard`、`--ui` 与 legacy 回退。
- 补齐实时生命周期、资料目录/文件打开、完整双语解释、10 条分页搜索，以及高级查看中的折叠动作、诊断和原始事件。

- 探索改为严格按分支聚合：分支名作为稳定探索 ID，同一分支内的多个任务和提交只更新一条探索记录，旧事件在数据库重建时自动折叠且仍保留原始审计；搜索页同时显示进行中、待合并、已合并、待归档或已遗弃的处置状态。
- 工作台分类升级为互斥主类型、受控多用途和自由标签；新增待复核状态，旧六类索引与 v1 包在升级或导入时保守迁移到 v2。
- Web 工作台支持主类型与科研用途组合筛选，复制给 Codex 的来源头会显示分类、用途、标签和复核状态。
- 工作台分类界面改为左侧主类型导航与顶部用途多选下拉；窄屏使用主类型下拉并保持表格横向可读。

- 工作台移除所有内置科研提示词，改为只读索引用户创建或外部导入的外置工具、提示词、科研流程、理论验证方法、常用理论和其他 Markdown 条目。
- 新增安全的工作台包预览、导入和导出，保留来源、作者、版本与内容哈希；内容仅在用户明确选择后复制给 Codex，不进入日常上下文，也不会自动执行、安装或联网。
- 既有 `workbench external` 事件和命令继续兼容，SQLite Schema 仍为 3。

- 新增实验性 Web Dashboard 2.0：`dashboard --ui auto|web|legacy`、本地 WebView2 白名单桥接、随单 EXE 打包的原生 Web 静态资源，以及初始化失败时的显式 Tkinter 回退；探索阶段 `auto` 仍保持旧界面。
- 新增科研地图、探索对比和证据矩阵；显式 catalog 关系与过程派生关系分开呈现，证据矩阵只接受已登记的 `supports`、`validates`、`contradicts`，未登记单元格不做负面推断。
- 增加桥接契约、路径限制、刷新合并、最后正常快照、Runtime 回退、前端无浏览器状态转换、静态资源打包与冻结 EXE bridge-ready 测试。

- 将对外产品名更新为 **Workflow Monitor**，Windows 可执行文件更名为 `workflow-monitor.exe`，并加入工作台图标与版本资源。

## 1.5.0

- 将 Dashboard 收敛为只读观察台，统一展示当前任务、阶段、探索、动作可用性和历史。
- 修复动作状态缓存失效导致的启动假死；窗口先显示，Git、SQLite、版本和刷新全部在后台单飞执行。
- 新增单快照动作可用性矩阵、差量页面更新和四态只读动作提示。
- 将独立记录页并入工作流，以任务、动作、阶段、探索和决策五类折叠树避免内容混杂；动作完整保留四种可用状态。
- 资料页改为标准目录折叠索引，展开目录时才加载条目，并在右侧显示只读详情。
- 生命周期条增加工作区、提交、推送和正式 Release 四项独立状态；恢复概览中的总体状态、判决、断点、阻塞、下一步和最近完成信息，并沿用分割线布局。
- 将全局搜索控件移入“搜索”页并移除快捷筛选；恢复用户触发的脱敏诊断 ZIP 导出，新增中英文状态“解释”页。
- 新增独立“诊断”页，按故障指纹展示当前问题、导出批次覆盖和清理回执；升级成功后分级清理旧版本的普通诊断并保留内部与数据完整性问题。
- 工作台改为“内置 / 外置”折叠树，新增追加式外置工具登记、更新、暂停、恢复和停用命令，不改变 SQLite Schema 3，也不自动运行外部程序。
- 将简洁 AI 生命周期规则内置到项目规范；用户无需复制命令或长提示词，高风险动作在对话中确认。
- CLI、事件 Schema 3、sidecar、SQLite 投影和本地 Git 安全边界保持兼容。

## 1.4.1

- 增加项目级跨进程单写者锁、可恢复活动任务 sidecar 与幂等 `end`。
- 增加 `task recover`、`task abandon`、构建身份及冻结 EXE UTF-8 输出保护。
- 增加本地脱敏诊断导出、Dashboard Bug 报告入口与分层并行测试。
- 精简 Dashboard 阶段展示，并在任务完成但阶段未更新时给出非阻塞提醒。

## Historical development notes

- Dashboard 将软件交付移出主窗口并收纳到“高级查看”：显示 EXE 与仓库源码一致性、最近正式 Release 的版本与时间，以及 Release 后尚未发布的软件文件修改；左上角明确标注稳定或探索分支。
- Dashboard 有未提交修改时不再重复显示任务文件数，也不再把仅有 HEAD 同步表述为修改已推送。

- 新增本地轮转、脱敏且不自动上传的诊断记录，以及 CLI/Dashboard 诊断 ZIP 导出和 GitHub Bug 报告入口。
- 为错误与冲突增加稳定分类、事件编号和安全下一步提示，Dashboard 刷新失败继续保留上次正常数据。
- 新增 fast/full/release 分层并行测试入口、分支覆盖率门禁及 PR/main 持续集成。

## 1.3.0

- 以结构化“阶段”页替代 Git DAG 时间线，移除提交搜索和提交跳转。
- 新增 `project show/update` 与 `stage list/show/start/update`，并为探索记录增加当前步骤、进展和下一步。
- 项目概览按项目资料、当前大阶段、当前执行、探索和资料分区显示，保留轻量发布状态判断和旧事件兼容。
- 启动事件投影失败时原子恢复事件日志、活动任务和临时探索分支；只读入口主动识别并重建结构不完整的 v3 数据库。
- 初始化固定创建 `resources/` 七类目录，资料命令与检查强制路径和索引一致，并提供旧布局安全迁移命令。
- Dashboard 资料页新增目录健康入口并精简文件控件；资料类型增加 `other`、`report`，工作台增加对外项目总结提示词。

## 1.2.0

- Dashboard 顶部新增当前 EXE/项目版本显示和非阻塞“检查更新”按钮，并移除已由原生流程覆盖的五项软件提示词。
- 收敛为项目目录内 Windows EXE-only，不再发布或支持 pipx、wheel 和 core ZIP。
- 将升级运行时移入项目自身的 `.project_hooks/runtime/`，Release 仅包含 EXE 和自动读取的 manifest。
- 新增 Windows x64 单文件 `project-hooks.exe`，支持空文件夹首次双击自动建仓、初始化并打开 Dashboard。
- 同一 EXE 保留完整 CLI 和 Git Hook 能力，并通过校验后的版本化 EXE 缓存完成便携升级。
- GitHub Release 同时发布 Windows EXE，并在 manifest 中记录下载地址和 SHA-256。

## 1.1.0

- 提升 Windows 升级可靠性：替换版本化核心目录遇到短暂文件占用时进行有限重试。
- 保持持久权限错误显式失败，避免静默掩盖无法完成的核心切换。

## 1.0.3

- 修复 GitHub Release 工作流中版本一致性校验的 Bash/Python 引号错误。
- 使用可读的 heredoc 校验标签、包和 `pyproject.toml` 三处版本，避免嵌套转义。

## 1.0.2

- 修复普通 CLI 在 Windows 英文系统传统代码页下输出中文时的编码失败。
- 统一 CLI 子进程测试的 UTF-8 解码，并兼容 Windows 8.3 短路径与规范路径的差异。

## 1.0.1

- 修复 Windows 英文环境中升级子进程无法输出中文 JSON 的编码错误。
- 启动器和升级器显式使用 UTF-8，并增加非 UTF-8 父环境回归测试。

## 1.0.0

- 将项目内复制源码的模板改为可通过 `pipx` 安装的全局工具。
- 增加 `init`、`update`、`version` 和公共 `--project` 接口。
- 增加 GitHub Release 核心包校验、版本化缓存、项目迁移与失败回滚。
- 增加受管文件冲突保护、安装清单和升级审计事件。
- 保持既有任务、探索、Dashboard、资料索引和事件 schema 1/2 兼容。
