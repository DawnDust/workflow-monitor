# Advanced usage

All commands run through the executable in the repository root.

## Daily commands

```powershell
.\workflow-monitor.exe context --format markdown
.\workflow-monitor.exe start --help
.\workflow-monitor.exe end --help
.\workflow-monitor.exe check
.\workflow-monitor.exe diagnostics status
.\workflow-monitor.exe diagnostics export
```

Run `./workflow-monitor.exe --help-all` for the complete command tree and `<command> --help` for exact arguments.

## Recovery

```powershell
.\workflow-monitor.exe task recover
.\workflow-monitor.exe task abandon --reason "Why work will not continue"
```

Abandonment appends an auditable record and releases active state. It does not delete or reset research files, staged changes, or branches.

## Updates

With no active task, a clean worktree, and synchronized `main`:

```powershell
.\workflow-monitor.exe update --from-exe <path-to-new-exe> --check
.\workflow-monitor.exe update --from-exe <path-to-new-exe>
```

Use `--from-exe <path>` with `--check` to preview changes before applying a local executable upgrade. Checking for the latest GitHub Release remains supported in the Dashboard. The updater verifies the candidate executable, stores versioned runtime files under `.project_hooks/runtime/`, migrates the project template, and rebuilds the local SQLite projection. It does not automatically commit, push, merge, or overwrite the permanent event log.

## Data model

- `maintenance/events.jsonl` is the Git-tracked append-only event source.
- `.project_hooks/maintenance.sqlite3` is a local rebuildable query projection.
- `.project_hooks/active-task.json` is recoverable active-task state.
- `resources/` stores registered project evidence and outputs.
- `resources/sparks/` stores free-form Markdown ideas; catalog registration is optional.

Do not manually rewrite historical event lines or edit SQLite.

## Verifying release artifacts

Every release publishes `workflow-monitor.exe`, `release-manifest.json`, and an SPDX JSON SBOM. Verify the downloaded executable before installing it:

```powershell
(Get-FileHash .\workflow-monitor.exe -Algorithm SHA256).Hash
gh attestation verify .\workflow-monitor.exe --repo DawnDust/workflow-monitor
gh attestation verify .\workflow-monitor.spdx.json --repo DawnDust/workflow-monitor
```

Compare the SHA-256 value with `release-manifest.json`. The manifest also states whether the executable was Authenticode-signed; unsigned builds remain supported and are disclosed explicitly.

See [resource paths and folders](workbench.md#resource-paths-and-folders) for reconciliation, folder commands, dependencies and blocked completion.
