"""CLI process entrypoint and top-level error boundary."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from ... import __version__
from .commands import *
from .parser import build_parser
from .agent_output import brief_context, verification_view, markdown_view, compact_result
from ...infrastructure.config_paths import has_project_config
from ...infrastructure.persistence.project_registry import registry_for
from ...infrastructure.persistence.transaction import MutationLockError
from ...infrastructure.system.diagnostics import create_failure_record
from ...infrastructure.system.runtime import UPDATE_CHILD_ENV
from ...infrastructure.system.updater import validate_project_event_schema
from ...infrastructure.system.updater import run_local_update
from ...infrastructure.system.build_notes import read_build_notes
from ...infrastructure.system.verification import invocation_fingerprint_cache


def _release_unstarted_inplace(root: Path | None, args: argparse.Namespace | None) -> None:
    if root is None or args is None:
        return
    reserved_inplace = getattr(args, "_reserved_inplace", None)
    if not reserved_inplace:
        return
    try:
        registry = registry_for(root)
        if registry:
            multi_worktree.release_unstarted_if_absent(registry, root, *reserved_inplace)
    except Exception:
        pass

def detect_project_root(explicit_project: Path | None = None, *, cwd: Path | None = None) -> Path | None:
    """Resolve explicit --project or walk up from cwd to the nearest workflow config."""
    if explicit_project is not None:
        return explicit_project.resolve()
    current = (cwd or Path.cwd()).resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if has_project_config(candidate):
            return candidate
    return None


def _json_dumps(value: object, args: argparse.Namespace | None = None, raw_args: list[str] | None = None) -> str:
    pretty = bool(getattr(args, "pretty", False)) or ("--pretty" in (raw_args or ()))
    if pretty:
        return json.dumps(value, ensure_ascii=False, indent=2)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def main(argv: list[str] | None = None) -> int:
    global ROOT
    raw_args = list(os.sys.argv[1:] if argv is None else argv)
    args: argparse.Namespace | None = None
    root: Path | None = None
    writer_context = None
    cache_context = None
    receipt_task_id = None
    before_events = None
    expanded_args = raw_args
    try:
        from .structured_input import expand
        expanded_args = expand(raw_args)
        args = build_parser().parse_args(expanded_args)
        if args.command == "agent-hook":
            from ...infrastructure.system.agent_hooks import handle_stdin

            def _hook_context(project_path: Path) -> str:
                set_project_root(project_path)
                rendered = markdown_view(brief_context(brief_data()), view="brief")
                try:
                    target = state_dir() / "session-brief.md"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(rendered, encoding="utf-8")
                except OSError:
                    pass
                return rendered

            print(
                json.dumps(
                    handle_stdin(
                        project_finder=discover_project_root,
                        context_loader=_hook_context,
                        fallback_root=args.project,
                    ),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            return 0
        if args.command == "events-merge":
            return multi_worktree.merge_driver_main([args.base, args.ours, args.theirs])
        if args.command == "build-notes":
            notes = read_build_notes()
            print(notes["markdown"] if args.format == "markdown" else _json_dumps(notes, args, raw_args))
            return 0
        if args.command == "init":
            root = (args.project or args.path).resolve()
        else:
            root = detect_project_root(args.project)
        if root is not None:
            set_project_root(root)
            ROOT = root
            cache_context = invocation_fingerprint_cache(root)
            cache_context.__enter__()
            assert_project_version_compatible(args)
            if not command_is_read_only(args) and args.command not in {"worktree", "install", "events", "_apply-update", "update"}:
                multi_worktree.assert_write_allowed(root, allow_pending=args.command == "start" and args.track in {"research", "experiment", "sandbox"})
            if args.command == "start":
                launched = multi_worktree.start(root, args, expanded_args)
                if launched is not None:
                    if getattr(args, "compact", False):
                        print(json.dumps(compact_result(launched), ensure_ascii=False, separators=(",", ":")))
                    else:
                        print(_json_dumps(launched, args, raw_args))
                    return 0
            if command_requires_project_lock(args):
                lock_state_dir = root / ".project_hooks" if args.command == "init" else state_dir()
                pending_writer_context = mutation_lock(
                    lock_state_dir,
                    command=".".join(filter(None, [args.command, getattr(args, f"{args.command}_command", None)])),
                    task_id=getattr(args, "task_id", None),
                    timeout=4.0,
                )
                try:
                    pending_writer_context.__enter__()
                except MutationLockError:
                    _release_unstarted_inplace(root, args)
                    raise
                writer_context = pending_writer_context
                before_events = set() if args.command == "init" else {e["event_id"] for e in load_events(journal_path())}
            elif args.command == "update" and not args.check:
                before_events = {e["event_id"] for e in load_events(journal_path())}
        if args.basic_help:
            output = DAILY_HELP
        elif args.help_all:
            output = FULL_HELP
        elif args.command == "version":
            import inspect
            version_kwargs = (
                {"compact": getattr(args, "compact", False)}
                if "compact" in inspect.signature(version_report).parameters
                else {}
            )
            output = version_report(root, **version_kwargs)
        elif args.command == "init":
            output = initialize_project(root, __version__)
        elif root is None:
            raise WorkflowError(
                "当前目录不在 Workflow Monitor 科研项目中；请先运行 `.\\workflow-monitor.exe init .`，"
                "或使用 `--project <path>`"
            )
        elif (multi_result := _multi_dispatch(args))[0]:
            output = multi_result[1]
        elif args.command == "update":
            if not args.from_exe:
                raise WorkflowError("请使用本地 EXE 升级：.\\workflow-monitor.exe update --from-exe <路径>")
            output = run_local_update(ROOT, args.from_exe, check_only=args.check)
        elif args.command == "_apply-update":
            if args.target_version != __version__:
                raise WorkflowError(
                    f"核心版本 {__version__} 与迁移目标 {args.target_version} 不一致"
                )
            minimum_schema = args.minimum_event_schema if args.minimum_event_schema is not None else 1
            maximum_schema = args.maximum_event_schema if args.maximum_event_schema is not None else SCHEMA_VERSION
            validate_project_event_schema(ROOT, minimum_schema, maximum_schema)
            output = apply_project_update(
                ROOT, args.target_version, executable_path=args.executable_path,
                cache_build_id=args.cache_build_id,
            )
        elif args.command is None:
            if not workflow_hook_installed():
                raise WorkflowError(
                    "项目维护尚未安装。请先运行 `.\\workflow-monitor.exe install`，"
                    "再运行 `.\\workflow-monitor.exe check`。"
                )
            output = action_overview_text(context_data())
        elif args.command == "start": output = start_task(args)
        elif args.command == "task":
            output = task_recover(args) if args.task_command == "recover" else task_abandon(args)
        elif args.command == "status": output = task_status()
        elif args.command == "branch-status": output = branch_status()
        elif args.command == "prepare-pr": output = prepare_pr()
        elif args.command == "check":
            report = inspect_repository(raise_on_error=True)
            output = {
                "status": "passed",
                "warnings": report["warnings"],
                "catalog_health": report["catalog_health"],
            }
        elif args.command == "install":
            output = {"status": install_git_hook(args.force)}
            if len(multi_worktree.list_worktrees(root)) > 1:
                output["worktree_migration"] = multi_worktree.enable(root, apply=False)
        elif args.command == "pre-commit": pre_commit_check(); output = {"status": "passed"}
        elif args.command == "context":
            if args.view == "full":
                data = context_data()
                output = data if args.format == "json" else markdown_context(data)
            elif args.view == "brief":
                data = brief_context(brief_data())
                output = data if args.format == "json" else markdown_view(data, view=args.view)
            else:
                data = verification_view(verification_data())
                output = data if args.format == "json" else markdown_view(data, view=args.view)
        elif args.command == "diagnostics": output = diagnostics_command(args)
        elif args.command == "report":
            from . import commands as runtime
            from .reporting import report
            output = report(runtime, args)
            if args.verify:
                from ...infrastructure.system.automatic_verification import run_missing
                record = read_active()
                verification = task_finish_preflight(record)["verification"]
                verification["problems"] = [item for item in verification["problems"] if item["suite"] == "fast"]
                output["logs"] = run_missing(root, record["task_id"], config(), verification)
        elif args.command == "attempt": output = get_attempt(current_branch())
        elif args.command in {"history", "explorations"}:
            output = render_records(query_output(args.command, args.limit), args.format)
        elif args.command == "exploration" and args.exploration_command == "archive-validated":
            output = archive_validated_exploration(
                args.branch,
                cleanup=args.cleanup,
                confirmed=args.confirmed,
            )
        elif args.command == "privacy" and args.privacy_command == "sanitize-events":
            output = sanitize_uncommitted_events(args.base_ref, apply=args.apply)
        elif args.command == "catalog": output = catalog_command(args, catalog_runtime())
        elif args.command == "db": output = db_command(args)
        else:
            if not getattr(args, "check_only", False) and getattr(args, "compact", False):
                receipt_task_id = read_active()["task_id"]
            output = finish_task(args)
        cached_brief = None
        if args.command == "start" and isinstance(output, dict):
            cached_brief = brief_data()
        if root is not None and not command_is_read_only(args) and args.command not in {"_apply-update", "events-merge", "pre-commit"}:
            refresh_session_brief_cache(cached_brief)
        if getattr(args, "compact", False) and isinstance(output, dict) and not getattr(args, "check_only", False):
            if args.command == "version":
                output = {key: value for key, value in output.items() if key != "template_hashes"}
            else:
                output = compact_result(output, task_id=receipt_task_id)
                if getattr(args, "next", None) and "next_actions" not in output:
                    output["next_actions"] = args.next
        if isinstance(output, str): print(output, end="")
        elif getattr(args, "compact", False):
            print(json.dumps(output, ensure_ascii=False, separators=(",", ":")))
        else: print(_json_dumps(output, args, raw_args))
        return 0
    except Exception as exc:
        _release_unstarted_inplace(root, args)
        command_parts = [str((args.command if args is not None else (raw_args[0] if raw_args else None)) or "overview")]
        for attribute in ("diagnostics_command", "db_command", "catalog_command",
                          "attempt_command", "exploration_command", "task_command",
                          ):
            value = getattr(args, attribute, None) if args is not None else None
            if value:
                command_parts.append(str(value))
        metadata = {
            "command": ".".join(command_parts),
            "application_version": __version__,
            "schema_version": SCHEMA_VERSION,
            "execution_mode": execution_mode(),
        }
        try:
            state = read_model().git_state(branch_policy()["default_branch"])
            metadata["git_state"] = {
                "relation": state.get("relation") or "unknown",
                "branch_kind": classify_branch(state.get("branch") or "").get("kind") or "unknown",
            }
        except Exception:
            pass
        if os.environ.get(UPDATE_CHILD_ENV) and args is not None and args.command == "_apply-update":
            try:
                child_record = create_failure_record((root or ROOT).resolve(), exc, **metadata)
                print(json.dumps({
                    "format": "workflow-monitor-update-error",
                    "diagnostic": child_record,
                }, ensure_ascii=False), file=os.sys.stderr)
            except Exception:
                print(str(exc), file=os.sys.stderr)
            return 1
        try:
            record = record_failure((root or ROOT).resolve(), exc, **metadata)
            message = format_failure(record)
        except Exception:
            message = str(exc)
        if "--compact" in expanded_args or "--compact" in raw_args:
            from .failure_output import failure_result
            from . import commands as runtime
            print(json.dumps(failure_result(runtime, exc, locals().get("record"), root, before_events),
                             ensure_ascii=False, separators=(",", ":")), file=os.sys.stderr)
        else:
            print(message, file=os.sys.stderr)
        return 1
    finally:
        if writer_context is not None:
            writer_context.__exit__(None, None, None)
        if cache_context is not None:
            cache_context.__exit__(None, None, None)


def _multi_dispatch(args):
    from . import commands as runtime
    from .multi_worktree_commands import dispatch
    return dispatch(runtime, args)
