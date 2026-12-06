# Workflow Monitor 当前测试版说明

## 待测变化

- **运行时委托与根目录升级替换加固**：
  - 加固 `runtime.py` 委托启动：统一模式下通过 `PROJECT_HOOKS_DELEGATED_EXE` 短路免除子进程重复哈希、为 `samefile` 增加规范路径回退防止沙箱下自举循环、按需透传 `stdin`（非交互命令强制 `stdin=DEVNULL`），并兼容仓库目录重命名后的 `current.json`（保留 `relative_executable` 与外部路径防篡改校验）。
  - 补齐 `build_identity.py`、`updater.py` 与 `automatic_verification.py` 中剩余 `subprocess.run` 调用的 `stdin=DEVNULL` 与超时保护。
  - `update --from-exe` 在写完缓存与指针后自动通过 NTFS 重命名退休旧壳并将新版 EXE 安全替换到项目根目录 `workflow-monitor.exe`（支持失败回滚与降级为 `cached-and-selected`），后续启动自动清理遗留 `runtime/retired/launcher-*.exe`。
- **3.0.0 P0 收口修复（隐私误报、跨换行符指纹、归档缓存清理、只读预览）**：
  - 隐私扫描消除 Python/Markdown 中 LaTeX 数学公式（转义 LaTeX 命令与公式内类盘符片段）误报 `absolute_path` 与 SQL/非密钥占位符（`?`、`%s`、`None`/`null`、`==`、`<redacted>`）误报 `credential`，同时保持真实 UNC/盘符/POSIX 路径与真实凭据检出及脱敏幂等。
  - 构建输入指纹升级为 `build-input-content-v4`，对非二进制 UTF-8 文本统一按 LF 归一化（保护 `.png`/`.ico` 等二进制原样字节并向后兼容 `build-input-content-v3`），同时将仓库 `.gitattributes` 受管块恢复与模板一致并在块外补齐全部前端/脚本/配置文本 `eol=lf` 与二进制规则。
  - 新增 `exploration archive-validated --cleanup [--confirmed]` 并在 `closure_preview`/`apply_closure` 中将 `__pycache__`、`.pytest_cache`、`.mypy_cache`、`.ruff_cache`、`*.pyc`/`*.pyo`、`.coverage*` 及根目录 `workflow-monitor.exe` 归为可安全忽略的运行缓存，继续严格保护 `.venv`、`build/`、`dist/`、`diagnostics-export/` 与其他用户被忽略输出。
  - 允许 `catalog scan --dry-run`、`catalog ingest --dry-run`、`catalog bulk-update --dry-run` 与未带 `--apply` 的 `privacy sanitize-events` 在无活动任务时以严格只读方式执行（不抢写锁、不刷新缓存、不写事件）。
- **3.0.0（Phase 6 + Phase 7 全面清理、Bug 修复与瘦身提速，保留 GitHub Release 能力）**：
  - 修复工作区假冲突检测（跳过非活动 `main` 基线对比、增量哈希变更文件、`workflow_id` 标识）、概览「待拍板」移除历史 `stage.revisions` 堆积、概览健康状态按真实完整度计算而非硬编码「待检查」、移除已下线的 `"workflow"` / `"research-stages"` 死视图。
  - 修复 `SessionStart` 蛇形字段与 `--project` 缓存未命中 bug 及 `PreToolUse` 护栏缺陷（统一至 PS1 并修复 `2>&1`、`git merge-base` 与子工作树越界问题）。
  - AI Tokens 与热路径提速：`AGENTS.md` ↔ Skills ↔ `maintenance/*.md` 去重升级至 Template 26；`brief`/`full`/`review list`/`status --all` 减噪；`dashboard_overview` 体积从 392.9 KB 降至 55.9 KB，`settings` 增加快路径（1.65 MB / 3.1s 降至 1.7 KB / ~116 ms）并懒加载原始事件；`version --compact` 与 `context --view brief` 跳过冗余 Git/全树扫描。
  - 只读 Dashboard 架构与 EXE 瘦身：精简 `core/actions.py` 与 `action_service.py`，清理前后端死 JS/CSS 与历史兼容命令/迁移分支（保留 `events.jsonl` 只追加重放、`.codex/` 回退、本地 `--from-exe` 升级与 GitHub Release 检查）；EXE 剔除 Tcl/Tk、`tzdata`、Win7/8 UCRT DLL 及未用标准库/废图（保留 `pycparser`、`libssl` 及 `pywebview` 所需 `win-arm64`/`win-x86` 运行时目录），单文件体积降至 ~11.39 MB；测试套路提速至 ~315s（77% 分支覆盖率）。
  - Windows 写路径稳定性修复：为原子文件替换、临时文件清理和独占锁发布补充 Windows `WinError 5/32/33` 短退避重试与无硬链回退；`snapshot()` 改为通过 `git ls-files` 尊重 `.gitignore` 并避免未提交新库挂起，同步剪枝 `software_input_files()`、`files_under()` 与 `reconcile_plan()` 扫描范围，并修复中断 `start` 后的 `task recover`/`task abandon` 死锁与异常。
  - 同轨道并发 `start` 与锁等待加固：对同工作树/同轨道 `start` 在抢全局锁前快速判重并返回结构化 `PH-C200` / `PH-W100` 错误、在获取目标工作树写锁后再原子预留（并在写锁竞争失败时自动回滚 `starting` 预留）、为 `invoke_workflow` 与 Git 子进程禁用 stdin 继承并强制超时、修复 Windows `ctypes` PID 活性判定及过期锁循环的超时边界检查。
- 工作流与搜索按页面独立加载，慢搜索不阻塞其他页面。搜索复用同一 Git 引用快照的合并证据，跳过无需判定合并的探索；历史分支读取告警短暂缓存并自动重试，手动刷新及资料、分支变化立即重新检查。

- 新版按页面加载数据，概览首屏延后读取搜索、历史和完整健康检查。「工作区」集中显示状态和异常，「搜索」按工作区和分支查任务、回执、篇章及已登记资料。项目工作区收进 `.worktrees/` 并共享运行程序。同一探索可先后承接多次任务。
- 旧工作区由确认后的升级流程统一迁入。归档清理检查提交、未跟踪文件和被忽略的输出。

- 新增显式启用的同一 clone 多工作树任务注册、全局编号、自动建树、暂停恢复和项目级监控。
- 文件、篇章及资料重叠显示来源和版本；研究判断由用户确认，版本变化使旧取舍重新待审。
- 审计状态先保存，事件按来源只追加同步；安装 clone 本地 Git 事件合并驱动，保留既有历史。

- 新增可选研究结果理解指南及概览页入口。
- 搜索分别显示归档状态与 Git 合并状态；归档默认隐藏，两项状态可独立筛选。
- 探索归档与搜索共用分支提交集成证据：祖先关系、主线历史中的完整同树快照或 squash 等价；只有分支提交包含对应 validated 记录时才可归档。旧版缺少 `attempt_id` 或 `exploration_id` 的记录，仅在同一任务的 validated 状态事件能关联到当前探索时接受。
- 本地 EXE 升级分别报告源码一致性、实际运行构建和项目模板结果。
- 测试说明内嵌到 EXE，支持脱离项目读取；测试构建与源码、说明和打包指南绑定。

## 测试步骤与预期结果

- 在包含历史探索和缺失旧分支的项目首次打开搜索，随后重复进入和刷新；核对任务、资料、归档与合并筛选结果。搜索未完成时切换到工作流，应独立显示当前页，旧搜索响应不得覆盖当前页或抢回焦点。新增资料、移动分支引用或恢复来源后，缓存应刷新。

- 在含旧任务树的临时项目预览并升级，核对工作区迁入后的分支、文件、审计日志和共享 EXE。
- 在「工作区」展开并检查冲突与路径；通过「搜索此工作区」查看活动任务和归档回执。在同一机器重复测量单工作区和三工作区的窗口出现、概览可用和无变化刷新时间。结束任务后继续同一工作流，核对任务编号变化及分支保持一致。

- 在临时 clone 预览并启用多工作树，创建三项探索并分别 report；status --all 和 Dashboard 应显示全部分支与进展，单树拒绝重复 start。
- 暂停后恢复、模拟路径失效与同步失败；任务保留、告警可见、同步重试不重复事件。
- 两任务编辑同一文件、篇章或资料，检查来源、用户确认和确认后的版本失效；普通 Git squash 应保留历史前缀并去重。

1. 在概览打开理解指南：打开固定维护文件，内容不设理解门禁。
2. 在搜索选择资料：默认没有归档历史；切换归档状态可查询历史路径，同时资料有效/缺失状态仍清晰显示。
3. 在探索中分别组合“已归档 + 已合并”与“未归档 + 已合并”：两种记录都应能出现；再组合类型和关键词、翻页及清除，结果取交集且清除恢复默认。
4. 在有 validated 探索的测试仓库检查 `exploration archive-validated`：已集成的完整分支树且包含 validated 记录时归档成功；缺少 `attempt_id` 或 `exploration_id` 的旧格式记录必须由同任务 validated 状态事件关联；记录未进入分支提交或集成证据不足时拒绝归档。新增未集成提交后，搜索状态应为“待合并”，不能沿用较早已发布的探索事件误报“已合并”。
5. 在项目外执行 `workflow-monitor.exe build-notes`：能读取本构建说明；关于页也可按需查看。
6. 对干净且符合升级条件的测试项目先运行 `update --from-exe <测试EXE路径> --check`：只给出预览；随后实际升级应更新受管理模板并返回运行构建、冲突和验证结果。
7. 保留一份定制指南后升级：保留定制内容并报告冲突，不能宣称完整升级；旧运行指针不能误选另一测试构建。

## 已知限制

- 此版本用于本地测试，不生成正式 Release manifest。
- 只有 EXE 无法重建完整源码；源码不一致时仍需要对应提交或补丁。
- 自定义维护文件的升级冲突需要审阅；归档历史保留，筛选不减少底层数据量。
- 此文件列出测试目标，不宣称手工测试通过；实际验证以生命周期回执和交付证据为准。

## 项目升级注意事项

使用本地升级入口，不把文件替换当作项目模板升级。实际升级要求无活动任务、干净且同步的 main；只读预览会列出阻塞。不要强制覆盖定制文件，不重新迁移已经完成的程序资料。

- **软件源码仓库 Windows 一次性过渡说明（`v3 -> v4`）**：若当前 `main` 上仍运行旧版 `build-input-content-v3` EXE 且既有前端/配置文本在本地检出为 CRLF，合并新版 `.gitattributes` 后首次执行 `update --from-exe` 前，请先在干净的 `main` 上执行一次 `git checkout-index --force --all` 以将未改动文本刷新为 LF，即可使旧版 EXE 的校验与新版 `build-input-content-v4` 指纹一致；完成此次升级后不再受 CRLF/LF 差异影响。

## 源码依据

源码仓库为 https://github.com/DawnDust/workflow-monitor 。本地构建对应的提交、未提交修改标记和输入指纹由构建程序附加；工作区含未提交修改时，提交号本身不代表完整源码快照。获取源码时需要对应修改或补丁，不从二进制反推源码完成状态。
