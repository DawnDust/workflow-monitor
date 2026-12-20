# Project workflows and parallel workspaces

Open the project's `workflow-monitor.exe`. **Overview** highlights issues, warnings, and catalog registration health. **Workspaces** lists live task cycles, uncommitted changes, history, stale worktree alerts, and unmanaged external Git worktrees.

## Start and continue work

Commit an initial baseline on `main` before starting an experiment from the shared entry point.

```powershell
.\workflow-monitor.exe start --kind analysis --scope "Verify the model" --track experiment --topic active-abp --compact
```

The response gives the workflow ID, task ID, and workspace path. Git checks out branch files separately under `.worktrees/<first-task-ID>-<topic>` and shares repository history. Stable tasks can run on the main checkout at the same time.

When running commands inside `.worktrees/<name>`, the CLI auto-detects that worktree automatically (explicit `--project "<workspace-path>"` still overrides):

```powershell
.\workflow-monitor.exe end --compact
.\workflow-monitor.exe start --workflow "<workflow-ID>" --kind analysis --scope "Continue the comparison" --compact
.\workflow-monitor.exe workflow show "<workflow-ID>"
```

A later task can reuse a workflow's branch and workspace after the previous task ends. Resume paused or blocked tasks with `task resume`. Use `status --all` and `workflow list` for project progress (pass `--full` for full history).

## Upgrade and close workflows

From the main project, run `update --from-exe "<new-executable>" --check` to review proposed workspace moves and blockers. Finish all outstanding tasks, then apply the confirmed upgrade. Migration uses Git to move workspaces and preserves unpublished files, task IDs, and journals. Use `worktree migrate --check` to inspect an interrupted move and `worktree migrate --apply` to resume it. Upgrade the shared program once from the main project.

Use the unified `workflow close` command to archive and optionally remove a workflow's linked worktree:

```powershell
.\workflow-monitor.exe workflow close <workflow-ID> --cleanup
.\workflow-monitor.exe workflow close <workflow-ID> --cleanup --confirmed
```

Omit `--cleanup` to archive without removing the directory. Add `--force` only when cleaning up an already-archived stale directory or when Git requires forced worktree removal. The archive retains the branch and task evidence, and **Workspaces** displays archived workflows as well as any unmanaged external worktrees.
