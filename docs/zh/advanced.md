# 高级使用

所有命令均通过仓库根目录的 EXE 运行。在 `.worktrees/<name>` 目录内运行时会自动识别当前工作树；需要时仍可通过 `--project <路径>` 显式覆盖。

## 日常命令

```powershell
.\workflow-monitor.exe context --view brief --format markdown
.\workflow-monitor.exe start --help
.\workflow-monitor.exe end --help
.\workflow-monitor.exe check
.\workflow-monitor.exe catalog acknowledge-missing <id> --reason "已移至外部归档"
.\workflow-monitor.exe workflow close <工作流ID> --cleanup
.\workflow-monitor.exe diagnostics status
.\workflow-monitor.exe diagnostics export
```

使用 `.\workflow-monitor.exe --help-all` 查看完整命令树，使用 `<命令> --help` 查看准确参数。

## 可配置验证与 Catalog 忽略规则

在 `.workflow-monitor/workflow.json` 中可配置：

- `verification_commands`：按套件名（如 `fast`、`full`、`release`）映射验证命令；为空时干净跳过。
- `verification_inputs`：可选的 `{ "prefixes": [...], "files": [...] }`，用于限定验证输入指纹范围。
- `catalog.ignore_dir_globs`：catalog 索引自动忽略的目录通配符（默认 `["*_assets", "assets", "__pycache__"]`）。
- `catalog.ignore_extensions`：catalog 索引自动忽略的文件扩展名（默认 `[".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ico"]`）。

将任一忽略列表设为 `[]` 即可关闭对应默认规则。

## 崩溃恢复

```powershell
.\workflow-monitor.exe task recover
.\workflow-monitor.exe task abandon --reason "不再继续的原因"
```

放弃只会追加可审计记录并解除活动状态，不会删除或重置科研文件、暂存改动或分支。

## 软件更新

在没有活动任务、工作区干净且 `main` 已同步时运行：

```powershell
.\workflow-monitor.exe update --from-exe <新版EXE路径> --check
.\workflow-monitor.exe update --from-exe <新版EXE路径>
```

升级时使用 `--from-exe <路径>`，可先加 `--check` 预览改动，再实际应用本地 EXE 升级；看板中仍支持检查 GitHub Release 最新版本。更新器会核验候选 EXE、将版本化运行时保存到 `.project_hooks/runtime/`，迁移项目模板并重建本地 SQLite 投影。它不会自动提交、推送、合并或覆盖永久事件日志。

## 数据模型

- `maintenance/events.jsonl` 是 Git 跟踪的追加式事件源。
- `.project_hooks/maintenance.sqlite3` 是可重建的本地查询投影。
- `.project_hooks/active-task.json` 保存可恢复的活动任务状态。
- `resources/` 保存精简预设目录（`plans/`、`notes/`、`sparks/`）及已登记自定义目录。
- `program/` 保存代码、依赖、Notebook 与运行输出，不登记到 catalog。

不要手工改写历史事件行或编辑 SQLite。

## 验证发行产物

每个发行版都会发布 `workflow-monitor.exe`、`release-manifest.json` 和 SPDX JSON SBOM。安装前请验证下载的可执行文件：

```powershell
(Get-FileHash .\workflow-monitor.exe -Algorithm SHA256).Hash
gh attestation verify .\workflow-monitor.exe --repo DawnDust/workflow-monitor
gh attestation verify .\workflow-monitor.spdx.json --repo DawnDust/workflow-monitor
```

将 SHA-256 与 `release-manifest.json` 对照。Manifest 也会明确说明 EXE 是否经过 Authenticode 签名；未签名构建仍受支持，但会被清楚标记。

资料核对、资源忽略规则和 blocked 流程见[资料页面说明](workbench.md)。
