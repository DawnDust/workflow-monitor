# Using the Dashboard

The Dashboard is an observation and navigation surface. Lifecycle writes are performed by the structured service through the AI agent or advanced CLI.

## Main views

The Dashboard uses four focused pages:

- **Overview:** issues and pending warnings, **catalog registration health** (registered count, unindexed documents, missing files, and acknowledged missing count), workspace metrics, current goal, judgment, breakpoint, and next steps.
- **Workspaces:** live workflow cycles, task status, uncommitted changes, branch history, stale worktree alerts, and unmanaged external Git worktrees.
- **Resources:** navigates the lean preset (`plans/`, `notes/`, `sparks/`) and custom resource directories, showing document-level registration status while auto-ignoring `*_assets` and image extensions.
- **Settings:** language, status explanations, advanced delivery or diagnostic views, and product information.

## Settings

**Language** changes local system text only. **Explanations** describes known workflow and Git states. **Advanced view** preserves version status, action availability, diagnostics, and raw events; expensive sections load only when expanded. **About** identifies DawnDust as the author and provides the official repository, manual, version, build commit, MIT License, issue, and private vulnerability-reporting links.

External links open only after an explicit click. Project content and diagnostic data are never uploaded automatically.

![Workflow Monitor Settings page](../assets/workflow-monitor-settings.png)

The theme and refresh controls remain in the top bar. They are not part of Settings.

## Resources and Sparks

Research materials live under the lean preset directories `resources/plans/`, `resources/notes/`, and `resources/sparks/` (plus any registered custom folders). `resources/sparks/` is a low-constraint Markdown idea pool: unregistered Sparks are valid, while optionally registered Sparks appear in the catalog. Program code, dependencies, notebooks, and runtime outputs belong in the root `program/` folder and are never registered as resources.

## Diagnostics

Internal failures can create local, rotating, redacted diagnostic records. Export produces a ZIP on the local machine. Review every file before attaching it to an Issue; nothing is uploaded automatically.

## Resource paths and folders

Resources provides a lightweight folder index and document-level registration list. The left tree shows names, nonzero counts, and warnings; the right pane shows the current folder purpose, location, and open action, followed by immediate subfolders and files. Unregistered and missing documents carry badges, and refresh preserves expansion, selection, and keyboard focus. Register custom folders with `catalog folder add --path <directory> --name <name> --purpose <purpose>`.

By default, catalog scanning and `check` automatically ignore `*_assets`, `assets`, `__pycache__`, and common image extensions (`.png`, `.jpg`, `.jpeg`, `.gif`, `.svg`, `.webp`, `.bmp`, `.ico`). Customize or disable these rules via `catalog.ignore_dir_globs` and `catalog.ignore_extensions` in `.workflow-monitor/workflow.json` (an empty list disables the default rule).

Before creating, editing, importing, moving, renaming, or deleting resources, the AI rereads `catalog folder index` (`--format json` for JSON). Import outputs intended for resource management with `catalog ingest <source> --kind output --folder <resources destination>`.

When a registered path is missing, first run `catalog reconcile` for a read-only project search. `catalog reconcile --apply` repairs uniquely identified SHA-256 matches while preserving catalog IDs and metadata. When a missing entry is intentionally known and should no longer warn, run `catalog acknowledge-missing <id> [--reason ...]`; pass `--clear` to remove the acknowledgment.

`check` is layered: pre-existing missing files and unindexed documents are reported as non-blocking warnings, while hard errors are reserved for corrupt configuration, ledger/SQLite issues, or resource paths escaping the repository.

For a genuinely blocked task, use `end --result blocked --note <summary> --blocker <reason> --evidence <evidence> --next <recovery-condition>`. Unfinished verification is recorded accurately. Command failure retains the active task; `task abandon` requires explicit confirmation. Repairs append workflow events without rewriting existing journal lines.
