# Advanced usage

All commands run through the executable in the repository root. When invoked from inside `.worktrees/<name>`, the CLI auto-detects that linked worktree; pass `--project <path>` to override explicitly.

## Daily commands

```powershell
.\workflow-monitor.exe context --view brief --format markdown
.\workflow-monitor.exe start --help
.\workflow-monitor.exe end --help
.\workflow-monitor.exe check
.\workflow-monitor.exe catalog acknowledge-missing <id> --reason "Moved externally"
.\workflow-monitor.exe workflow close <workflow-ID> --cleanup
.\workflow-monitor.exe diagnostics status
.\workflow-monitor.exe diagnostics export
```

Run `.\workflow-monitor.exe --help-all` for the complete command tree and `<command> --help` for exact arguments.

## Configurable verification and catalog ignores

In `.workflow-monitor/workflow.json`:

- `verification_commands`: mapping of suite names (e.g. `fast`, `full`, `release`) to commands; skipped cleanly when empty.
- `verification_inputs`: optional `{ "prefixes": [...], "files": [...] }` scoping the verification input fingerprint.
- `catalog.ignore_dir_globs`: directory globs ignored by catalog indexing (default `["*_assets", "assets", "__pycache__"]`).
- `catalog.ignore_extensions`: file extensions ignored by catalog indexing (default `[".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ico"]`).

Setting either ignore list to `[]` disables that default ignore rule.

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
- `resources/` stores lean presets (`plans/`, `notes/`, `sparks/`) and registered custom folders.
- `program/` stores code, dependencies, notebooks, and runtime outputs (never registered in the catalog).

Do not manually rewrite historical event lines or edit SQLite.

## Verifying release artifacts

Every release publishes `workflow-monitor.exe`, `release-manifest.json`, and an SPDX JSON SBOM. Verify the downloaded executable before installing it:

```powershell
(Get-FileHash .\workflow-monitor.exe -Algorithm SHA256).Hash
gh attestation verify .\workflow-monitor.exe --repo DawnDust/workflow-monitor
gh attestation verify .\workflow-monitor.spdx.json --repo DawnDust/workflow-monitor
```

Compare the SHA-256 value with `release-manifest.json`. The manifest also states whether the executable was Authenticode-signed; unsigned builds remain supported and are disclosed explicitly.

See [resource paths and folders](workbench.md#resource-paths-and-folders) for reconciliation, asset ignores, and blocked completion.
