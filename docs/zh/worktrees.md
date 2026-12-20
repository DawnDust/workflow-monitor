# 统一工作流与并行工作区

项目根目录的 `workflow-monitor.exe` 是统一入口。「概览」聚焦异常、警告与资料登记健康度。「工作区」汇总各分支的实时任务周期、未提交改动、历史记录、残留工作树提醒，以及未纳管的外部 Git 工作树。

## 开始和继续

在主工作区提交初始基线后，从共享入口开始实验。

```powershell
.\workflow-monitor.exe start --kind analysis --scope "验证模型" --track experiment --topic active-abp --compact
```

工具返回工作流 ID、任务 ID 和工作区路径。工作区位于 `.worktrees/<首任务ID>-<主题>`，独立检出分支文件并共享 Git 历史。主线的稳定任务可以同时运行。

在 `.worktrees/<name>` 目录内运行命令时会自动识别该工作树（显式 `--project "<工作区路径>"` 仍可覆盖）：

```powershell
.\workflow-monitor.exe end --compact
.\workflow-monitor.exe start --workflow "<工作流ID>" --kind analysis --scope "继续对照" --compact
.\workflow-monitor.exe workflow show "<工作流ID>"
```

原任务结束后，后续任务可复用分支和目录。暂停或阻塞的任务使用 `task resume` 继续。使用 `status --all` 与 `workflow list` 查看项目进展（查全量历史加 `--full`）。

## 升级与收尾

旧项目在主目录运行 `update --from-exe "<新版EXE>" --check`，查看旧工作区的移动目标和阻塞原因。相关任务全部结束后，确认并执行升级。迁移会保存未提交文件、任务 ID 和日志，通过 Git 移动工作区。失败后用 `worktree migrate --check` 检查进度，确认后用 `worktree migrate --apply` 续办。共享程序的更新在主项目执行一次。

统一使用 `workflow close` 归档并按需清理关联工作树：

```powershell
.\workflow-monitor.exe workflow close <工作流ID> --cleanup
.\workflow-monitor.exe workflow close <工作流ID> --cleanup --confirmed
```

省略 `--cleanup` 可仅归档不删目录。仅在清理已归档的残留目录或 Git 要求强制移除工作树时添加 `--force`。归档保留任务证据和分支，「工作区」页也会显示已归档工作流及未纳管的外部工作树。
