# Maintenance and experiments

Workflow Monitor keeps predictable maintenance separate from parallel experimentation using two tracks: `stable` and `experiment`.

## Stable maintenance

Use the `stable` track on `main` for documentation, known fixes, routine refactoring, and other changes whose intended behavior is understood.

## Parallel experiments

Use the `experiment` track with `--topic <slug>` when testing a new theory, algorithm, architecture, or uncertain behavior in an isolated linked worktree under `.worktrees/`. Each attempt records its branch, optional hypothesis/evidence/conclusion, and disposition. A validated attempt may prepare a Squash pull request, but merging always waits for explicit user approval.

## Typical lifecycle

Single-shot loop (default):

1. Start a task: `.\workflow-monitor.exe start --track stable --scope "..." --compact` (or `--track experiment --topic <slug>`).
2. Make changes (inside `.worktrees/<name>`, CWD auto-detection automatically targets that worktree; explicit `--project <path>` still overrides).
3. End the task in one step: `.\workflow-monitor.exe end --compact`. `pre-commit` no longer requires a prior `report` command.

For longer multi-batch tasks, run `report --verify fast --compact` at useful checkpoints. If configured in `.workflow-monitor/workflow.json`, `verification_commands` (and optional `verification_inputs`) run automatically; when `verification_commands` is empty, verification is skipped cleanly.

Crashes do not justify deleting state. Use `task recover` to resume or explicitly abandon the task with `task abandon --reason "..."`.

## Sparks and resources

Research materials live in the lean preset directories (`resources/plans/`, `resources/notes/`, `resources/sparks/`) or registered custom folders, while code and runtime outputs belong in `program/` (never registered as resources).

Catalog indexing is document-level and automatically ignores `*_assets`, `assets`, `__pycache__`, and image extensions (configurable via `catalog.ignore_dir_globs` and `catalog.ignore_extensions` in `workflow.json`). `check` is layered: pre-existing missing and unindexed documents are non-blocking warnings; known missing items can be silenced with `catalog acknowledge-missing <id> [--reason ...] [--clear]`.

For a genuinely blocked task, use `end --result blocked --note <summary> --blocker <reason> --evidence <evidence> --next <recovery-condition>`. Unfinished verification is recorded accurately. Repairs append workflow events without rewriting historical journal lines.
