"""Project maintenance command implementation backed by SQLite and JSONL events."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from .errors import WorkflowError
from .parser import build_parser
from ... import __version__
from ...infrastructure.persistence.active_task import (
    ActiveTaskError,
    delete_active_state,
    load_active_state,
    restore_active_row,
    save_active_state,
)
from .catalog_commands import (
    CatalogRuntime,
    catalog_command,
    decode_item,
)
from ...infrastructure.system.diagnostics import (
    cleanup_resolved_diagnostics,
    diagnostics_status,
    execution_mode,
    export_diagnostics,
    format_failure,
    open_bug_report,
    record_failure,
    resolve_diagnostic,
)
from ...infrastructure.git import client as git_ops
from ...infrastructure.system.health import active_task_errors
from ...infrastructure.system.finish_preflight import assemble_finish_preflight
from ...infrastructure.persistence.read_model import (
    MaintenanceReadModel,
    ReadModelError,
    action_overview_text,
    git_state_summary,
)
from ...core.events import canonical_json, new_event, resolve_timezone, validate_event
from ...infrastructure.persistence.store import (
    SCHEMA_VERSION,
    StoreError,
    ensure_database,
    journal_hash,
    load_events,
    rebuild,
    record_events,
)
from ...infrastructure.persistence.database import (
    DatabaseError,
    ProjectDatabase,
    repository,
    verification_snapshot,
)
from ...infrastructure.system.project_manager import (
    DEFAULT_CATALOG_CONFIG,
    HOOK_TEMPLATE,
    apply_project_update,
    ensure_lean_resource_directories,
    initialize_project,
    installation_record,
    write_json,
)
from ...infrastructure.system.resource_layout import catalog_consistency_issues, catalog_health_summary
from ...core.resource_gate import normalize_references
from ...infrastructure.config_paths import (
    has_project_config,
    resolve_config_path,
    resolve_installation_path,
    resolve_installation_relative,
)
from ...infrastructure.system.updater import version_report
from ...infrastructure.persistence.atomic_io import atomic_replace, safe_unlink
from ...infrastructure.persistence.transaction import mutation_lock, read_writer_lock
from ...infrastructure.system.runtime import is_frozen
from ...infrastructure.system.verification import (
    clear_test_receipts,
    get_cached_file_sha256,
    get_cached_snapshot,
    invalidate_fingerprint_cache,
    invalidate_snapshot_cache,
    invocation_fingerprint_cache,
    is_stat_fresh_for_baseline,
    load_test_receipts,
    put_cached_file_sha256,
    put_cached_snapshot,
    receipt_summary,
    record_invocation_baseline,
    work_content_fingerprint,
)
from ...infrastructure.git.build_identity import build_identity
from ...application.action_service import WorkflowActionService
from ...composition import build_action_service
from ...core.branches import classify_branch as classify_branch_with_policy
from ...core.privacy import added_json_findings, added_line_categories, sanitize_public_payload
from ...infrastructure.persistence.project_registry import registry_for
from ...infrastructure.system import multi_worktree


ROOT = Path.cwd().resolve()
MARKER = resolve_config_path(ROOT)
TASK_ID_RE = re.compile(r"^\d{8}_[a-z0-9][a-z0-9_-]*_\d{3}$")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MANAGED_HOOK_MARKER = "# project-maintenance-hooks managed"
TRACKED_HOOKS_DIR = ".githooks"
STATIC_READ_ORDER = [
    "maintenance/CORE.md",
]
DEFAULT_BRANCH_POLICY = {
    "default_branch": "main",
    "exploration_types": ["experiment"],
    "archive_prefix": "archive",
    "success_integration": "squash_pr",
    "require_user_merge_confirmation": True,
}
LEGACY_BRANCH_POLICY = {
    **DEFAULT_BRANCH_POLICY,
    "exploration_types": ["research", "experiment", "sandbox"],
}
DEFAULT_STORE = {
    "engine": "sqlite",
    "database": ".project_hooks/maintenance.sqlite3",
    "journal": "maintenance/events.jsonl",
    "schema_version": SCHEMA_VERSION,
}
STATE_ARGUMENTS = (
    "goal", "current_step", "judgment", "breakpoint", "blocker", "status",
)
DAILY_HELP = """\
usage: workflow-monitor [-h] [--help-all] [--project PATH] {context,start,report,end,diagnostics,privacy} ...

项目内维护入口。冻结 EXE 无参数启动桌面界面；AI 代理使用显式子命令。

日常命令:
  context     读取上下文；AI 使用 --view brief，门禁使用 --view verification
  start       开始任务生命周期
  report      按需填报进展与证据
  end         完成任务生命周期
  diagnostics 查看或导出本地脱敏诊断
  privacy     安全脱敏基线之后的事件差量

AI 常用:
  context --view brief --format markdown
  start --scope "目标" --compact
  end --compact
  start/end 的任务 ID 可省略；完整输出和显式 ID 保持兼容。

首次使用:
  .\\workflow-monitor.exe init .
  .\\workflow-monitor.exe check

使用 --help-all 查看全部高级命令；使用 <命令> --help 查看参数。
"""
FULL_HELP = """\
usage: workflow-monitor [-h] [--help-all] [--project PATH] <command> ...

日常命令:
  context, start, report, end, diagnostics

仓库维护:
  init, install, update, version, check, status, branch-status

状态与记录:
  history, explorations, catalog

探索流程:
  attempt show, prepare-pr

数据维护:
  db, diagnostics, privacy

多工作树并行:
  workflow list/show/close
  worktree enable --check|--apply, worktree list/migrate
  status/context --all, task pause/resume/heartbeat, events sync

内部 Git Hook 命令不显示。
使用 <命令> --help 查看详细参数。
"""


def clean_text(value: str | None, label: str, maximum: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        raise WorkflowError(f"{label}不能为空")
    if len(text) > maximum:
        raise WorkflowError(f"{label}最多允许 {maximum} 个字符")
    return text


def discover_project_root(start: Path | None = None) -> Path | None:
    """Find the closest project marker without depending on package location."""
    current = (start or Path.cwd()).resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if has_project_config(candidate):
            return candidate
    return None


def set_project_root(path: Path) -> None:
    global ROOT, MARKER
    ROOT = path.resolve()
    MARKER = resolve_config_path(ROOT)


def config() -> dict:
    target = MARKER if MARKER.is_file() else (resolve_config_path(ROOT) if has_project_config(ROOT) else None)
    if target is None or not target.is_file():
        raise WorkflowError("缺少 .workflow-monitor/workflow.json（或兼容配置 .codex/project-maintenance-workflow.json）")
    data = json.loads(target.read_text(encoding="utf-8"))
    data.setdefault("timezone", "Asia/Shanghai")
    data.setdefault("state_dir", ".project_hooks")
    data.setdefault("core_read_order", STATIC_READ_ORDER)
    data.setdefault("context_command", ".\\workflow-monitor.exe context --view brief --format markdown")
    data.setdefault("maintenance_store", DEFAULT_STORE)
    data.setdefault("git_auto_commit", {"enabled": True, "eligible_task_sizes": ["large"]})
    data.setdefault("branch_policy", DEFAULT_BRANCH_POLICY)
    data.setdefault("catalog", {
        "ignore_dir_globs": list(DEFAULT_CATALOG_CONFIG["ignore_dir_globs"]),
        "ignore_extensions": list(DEFAULT_CATALOG_CONFIG["ignore_extensions"]),
    })
    return data


def installed_project_version() -> str | None:
    path = resolve_installation_path(ROOT)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        value = data.get("application_version") or data.get("core_version")
        return str(value) if value else None
    except (OSError, ValueError):
        return None


def command_is_read_only(args: argparse.Namespace) -> bool:
    if args.command == "workflow":
        return args.workflow_command != "close" or not args.confirmed
    if args.command == "worktree":
        return args.worktree_command == "list" or (args.worktree_command in {"enable", "migrate"} and args.check) or (args.worktree_command == "remove" and not args.confirmed)
    if args.command == "end" and getattr(args, "check_only", False):
        return True
    if args.command in {None, "version", "context", "check", "status", "branch-status",
                        "history", "explorations", "diagnostics", "agent-hook"}:
        return True
    if args.command == "update" and args.check:
        return True
    if args.command == "attempt" and args.attempt_command == "show":
        return True
    if args.command == "db" and args.db_command in {"status", "verify"}:
        return True
    if args.command == "exploration" and (
        args.exploration_command == "archive-validated"
        and getattr(args, "cleanup", False)
        and not getattr(args, "confirmed", False)
    ):
        return True
    if args.command == "privacy" and (
        args.privacy_command == "sanitize-events"
        and not getattr(args, "apply", False)
    ):
        return True
    if args.command == "catalog" and (
        args.catalog_command in {"list", "show", "context"}
        or (args.catalog_command == "reconcile" and not args.apply)
        or (args.catalog_command in {"scan", "ingest", "bulk-update"} and getattr(args, "dry_run", False))
        or (args.catalog_command == "folder" and args.folder_command in {"list", "index"})
    ):
        return True
    return False


def command_requires_project_lock(args: argparse.Namespace) -> bool:
    """The update parent stages a verified EXE; its migration child owns writes."""
    if args.command == "start" and registry_for(ROOT) and (getattr(args, "track", None) in {"research", "experiment", "sandbox"}) and not os.environ.get(multi_worktree.RESERVATION_ENV):
        return False
    if args.command == "task" and args.task_command in {"recover", "abandon"}:
        registry = registry_for(ROOT)
        if registry:
            task = registry.task(args.task_id) if getattr(args, "task_id", None) else registry.active(ROOT)
            if task and (
                Path(task["path"]).resolve() != ROOT.resolve()
                or (args.task_command == "recover" and not json.loads(task["state_json"]).get("record"))
            ):
                return False
    return not command_is_read_only(args) and args.command not in {"update", "events-merge", "worktree"}


def assert_project_version_compatible(args: argparse.Namespace) -> None:
    installed = installed_project_version()
    registry = registry_for(ROOT) if (ROOT / ".git").exists() else None
    if registry and registry.setting("unified"):
        installation = resolve_installation_path(Path(registry.setting("primary_root")))
        if installation.is_file():
            metadata = json.loads(installation.read_text(encoding="utf-8"))
            installed = metadata.get("application_version") or metadata.get("core_version")
    if (installed and installed != __version__ and args.command not in {"_apply-update", "update"}
            and not command_is_read_only(args)):
        raise WorkflowError(
            f"项目模板版本为 {installed}，当前 EXE 为 {__version__}；"
            "写操作前请运行 `.\\workflow-monitor.exe update`"
        )


def state_dir() -> Path:
    return ROOT / config()["state_dir"]


def database_path() -> Path:
    return ROOT / config()["maintenance_store"]["database"]


def journal_path() -> Path:
    return ROOT / config()["maintenance_store"]["journal"]


def database() -> ProjectDatabase:
    try:
        return repository(ensure_database(database_path(), journal_path()))
    except (DatabaseError, StoreError) as exc:
        raise WorkflowError(str(exc)) from exc


def read_model() -> MaintenanceReadModel:
    return MaintenanceReadModel(database_path(), journal_path(), current_branch)


def timestamp() -> str:
    timezone = config()["timezone"]
    return datetime.now(resolve_timezone(timezone)).strftime(f"%Y-%m-%d %H:%M:%S（{timezone}）")


def emit(event_type: str, *, branch: str, task_id: str | None, payload: dict,
         event_id: str | None = None, occurred_at: str | None = None) -> dict:
    return new_event(
        event_type, branch=branch, task_id=task_id, payload=payload,
        timezone=config()["timezone"], event_id=event_id, occurred_at=occurred_at,
    )


def persist(events: list[dict]) -> None:
    try:
        record_events(database_path(), journal_path(), state_dir(), events)
        try:
            rel_journal = journal_path().relative_to(ROOT).as_posix()
        except ValueError:
            rel_journal = "maintenance/events.jsonl"
        invalidate_snapshot_cache(clear_paths=(rel_journal,))
    except (DatabaseError, StoreError) as exc:
        raise WorkflowError(str(exc)) from exc


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(baseline: dict[str, dict] | None = None) -> dict[str, dict]:
    cached = get_cached_snapshot(ROOT)
    if cached is not None:
        return dict(cached)
    ignored_dirs = {".git", ".project_hooks", ".worktrees", "__pycache__", ".pytest_cache", "node_modules", ".venv"}
    result: dict[str, dict] = {}
    now_ns = time.time_ns()
    max_hash_size = 8 * 1024 * 1024

    def _entry_for(rel: str, path: Path) -> dict | None:
        if path.is_symlink() or not path.is_file():
            return None
        stat = path.stat()
        item = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        if stat.st_size <= max_hash_size:
            cached_hex = get_cached_file_sha256(ROOT, rel, stat)
            if cached_hex is not None:
                item["sha256"] = cached_hex
            else:
                prev = baseline.get(rel) if isinstance(baseline, dict) else None
                if isinstance(prev, dict) and prev.get("sha256") and is_stat_fresh_for_baseline(stat, prev, now_ns):
                    digest_hex = prev["sha256"]
                    put_cached_file_sha256(ROOT, rel, stat, digest_hex)
                    item["sha256"] = digest_hex
                else:
                    digest_hex = sha256(path)
                    put_cached_file_sha256(ROOT, rel, stat, digest_hex)
                    item["sha256"] = digest_hex
        return item

    git_paths = git_ops.visible_paths(ROOT) if is_git_repo() else None
    if git_paths is not None:
        for rel in git_paths:
            if any(part in ignored_dirs for part in Path(rel).parts):
                continue
            path = ROOT / rel
            try:
                item = _entry_for(rel, path)
            except OSError:
                continue
            if item is not None:
                result[rel] = item
        put_cached_snapshot(ROOT, result)
        return dict(result)
    for base, dirs, files in os.walk(ROOT, followlinks=False):
        base_path = Path(base)
        dirs[:] = [
            name for name in dirs
            if name not in ignored_dirs
            and not (base_path / name).is_symlink()
            and not (base_path / name).is_junction()
        ]
        for name in files:
            path = base_path / name
            try:
                rel = path.relative_to(ROOT).as_posix()
                item = _entry_for(rel, path)
            except OSError:
                continue
            if item is not None:
                result[rel] = item
    put_cached_snapshot(ROOT, result)
    return dict(result)


def changed(before: dict, after: dict) -> list[str]:
    return sorted({*before, *after} - {p for p in before.keys() & after.keys() if before[p] == after[p]})


def run_git(args: list[str], *, env: dict | None = None, check: bool = True):
    return git_ops.run(ROOT, args, env=env, check=check)


def is_git_repo() -> bool:
    return git_ops.is_repository(ROOT)


def git_dirty_paths() -> list[str]:
    return git_ops.dirty_paths(ROOT)


def current_branch() -> str:
    if not is_git_repo():
        raise WorkflowError("当前目录不是 Git 仓库")
    branch = git_ops.current_branch(ROOT)
    if branch is None:
        raise WorkflowError("当前处于 detached HEAD，不能运行分支维护生命周期")
    return branch


def branch_policy() -> dict:
    policy = config()["branch_policy"]
    if policy not in (DEFAULT_BRANCH_POLICY, LEGACY_BRANCH_POLICY):
        raise WorkflowError("branch_policy 与项目维护协议不一致")
    return policy


def classify_branch(branch: str) -> dict:
    policy = branch_policy()
    read_policy = {
        **policy,
        "exploration_types": list(dict.fromkeys([
            *policy.get("exploration_types", ()),
            *LEGACY_BRANCH_POLICY["exploration_types"],
        ])),
    }
    return classify_branch_with_policy(branch, read_policy)


def ref_exists(ref: str) -> bool:
    return run_git(["show-ref", "--verify", "--quiet", ref], check=False).returncode == 0


def assert_main_matches_origin() -> None:
    default = branch_policy()["default_branch"]
    if ref_exists(f"refs/remotes/origin/{default}"):
        if run_git(["rev-parse", default]).stdout.strip() != run_git(["rev-parse", f"origin/{default}"]).stdout.strip():
            raise WorkflowError(f"本地 {default} 与已知 origin/{default} 不一致；请先同步后重试")


def markdown_link_errors(*, ignore_resources: bool = False) -> list[str]:
    errors: list[str] = []
    folder = ROOT / "maintenance"
    for path in folder.rglob("*.md") if folder.is_dir() else []:
        text = path.read_text(encoding="utf-8")
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
            clean = target.strip().strip("<>")
            if not clean or clean.startswith(("#", "http://", "https://", "mailto:")):
                continue
            resolved = (path.parent / unquote(clean.split("#", 1)[0])).resolve()
            if ignore_resources:
                try:
                    resolved.relative_to((ROOT / "resources").resolve())
                except ValueError:
                    pass
                else:
                    continue
            if not resolved.exists():
                errors.append(f"Markdown 断链: {path.relative_to(ROOT).as_posix()} -> {clean}")
    return errors


def inspect_repository(
    *, raise_on_error: bool = False, include_catalog_consistency: bool = True,
) -> dict:
    cfg = config()
    errors: list[str] = []
    warnings: list[str] = []
    catalog_health = {
        "all_registered": True,
        "registered_count": 0,
        "unregistered_files": [],
        "missing_files": [],
        "acknowledged_missing_count": 0,
    }
    if cfg.get("version") != 3:
        errors.append("项目维护配置必须为 version=3")
    if cfg.get("core_read_order") != STATIC_READ_ORDER:
        errors.append("core_read_order 与 SQLite 工作流不一致")
    store = cfg.get("maintenance_store")
    if not isinstance(store, dict) or any(store.get(key) != value for key, value in DEFAULT_STORE.items()):
        errors.append("maintenance_store 与 SQLite 工作流不一致")
    installed = installed_project_version()
    if installed and installed != __version__:
        errors.append(f"项目模板版本 {installed} 与当前 EXE {__version__} 不一致；请运行 .\\workflow-monitor.exe update")
    try:
        branch_policy()
    except WorkflowError as exc:
        errors.append(str(exc))
    for rel in [*STATIC_READ_ORDER, "maintenance/README.md", "maintenance/events.jsonl",
                resolve_installation_relative(ROOT).as_posix(), f"{TRACKED_HOOKS_DIR}/pre-commit"]:
        if not (ROOT / rel).is_file():
            errors.append(f"缺少维护文件: {rel}")
    for rel in ("maintenance/current_task.md", "maintenance/change_archive.md", "maintenance/decision_log.md", "maintenance/exploration_log.md"):
        if (ROOT / rel).exists():
            errors.append(f"旧动态维护文件仍存在: {rel}")
    lock_info = read_writer_lock(state_dir())
    if lock_info and lock_info.get("status") == "unreadable":
        errors.append(f"写锁文件损坏或不可读: {lock_info.get('path')}")
    errors.extend(markdown_link_errors(ignore_resources=True))
    connection = None
    try:
        connection = database()
        integrity = connection.integrity()
        errors.extend(active_task_errors(connection.active_task_ids()))
        catalog_items = [
            decode_item(row) for row in connection.catalog_items()
        ]
        if integrity != "ok":
            errors.append(f"SQLite integrity_check: {integrity}")
        if include_catalog_consistency:
            summary = catalog_health_summary(ROOT, catalog_items, connection.catalog_folders(), config=cfg)
            errors.extend(issue["message"] for issue in summary["hard_issues"])
            for issue in summary["warnings"]:
                if issue.get("code") == "PRESET_DIRECTORY_MISSING":
                    continue
                warnings.append(issue["message"])
            catalog_health = {
                "all_registered": bool(summary["all_registered"]),
                "registered_count": int(summary["registered_count"]),
                "unregistered_files": list(summary["unregistered_files"]),
                "missing_files": list(summary["missing_files"]),
                "acknowledged_missing_count": int(summary["acknowledged_missing_count"]),
            }
    except (WorkflowError, DatabaseError) as exc:
        errors.append(f"维护数据库检查失败: {exc}")
    finally:
        if connection is not None:
            connection.close()
    if errors and raise_on_error:
        raise WorkflowError("项目维护检查失败:\n- " + "\n- ".join(errors))
    return {
        "status": "failed" if errors else "passed",
        "errors": errors,
        "warnings": warnings,
        "catalog_health": catalog_health,
    }


def check_repository(
    *, raise_on_error: bool = False, include_catalog_consistency: bool = True,
) -> list[str]:
    return inspect_repository(
        raise_on_error=raise_on_error,
        include_catalog_consistency=include_catalog_consistency,
    )["errors"]


def active_row(connection: ProjectDatabase | None = None) -> dict | None:
    registry = registry_for(ROOT) if is_git_repo() else None
    if registry:
        row = registry.active(ROOT)
        if not row:
            return None
        state = multi_worktree.decode_state(row)
        return {"task_id": row["task_id"], "started_at": row["started_at"], "branch": row["branch"], "record_json": canonical_json(state.get("record", {})), "state_updated": int(state.get("checkpoint_recorded", False))}
    owned = connection is None
    connection = connection or database()
    row = connection.latest_active_task()
    if owned:
        connection.close()
    return row


def read_active(*, include_suspended: bool = False) -> dict:
    registry = registry_for(ROOT) if is_git_repo() else None
    if registry:
        row = registry.active(ROOT)
        if not row:
            raise WorkflowError("没有活动任务")
        state = multi_worktree.decode_state(row)
        if not state.get("record"):
            raise WorkflowError("任务启动尚未完成，请运行 task recover")
        if row["status"] in {"paused", "blocked"} and not include_suspended:
            raise WorkflowError("任务已暂停或阻塞，请先 task resume")
        return {**state["record"], "state_updated": bool(state.get("checkpoint_recorded")), "recovery_phase": row["status"], "finish": state.get("finish")}
    try:
        state = load_active_state(state_dir())
    except ActiveTaskError as exc:
        raise WorkflowError(str(exc)) from exc
    if state is not None:
        record = json.loads(json.dumps(state["record"], ensure_ascii=False))
        record["state_updated"] = bool(state["state_updated"])
        record["recovery_phase"] = state["phase"]
        record["finish"] = state.get("finish")
        return record
    connection = database()
    row = active_row(connection)
    connection.close()
    if row is None:
        raise WorkflowError("没有活动任务")
    record = json.loads(row["record_json"])
    record["state_updated"] = bool(row["state_updated"])
    return record


def save_active(
    record: dict,
    *,
    state_updated: int = 0,
    phase: str = "active",
    finish: dict | None = None,
) -> None:
    registry = registry_for(ROOT) if is_git_repo() else None
    if registry:
        registry.save(ROOT, record, state_updated=state_updated, phase=phase, finish=finish)
    save_active_state(
        state_dir(), record, state_updated=bool(state_updated),
        phase=phase, finish=finish,
    )
    connection = database()
    connection.upsert_active_task(record, canonical_json(record), state_updated)
    connection.close()


def delete_active(task_id: str) -> None:
    registry = registry_for(ROOT) if is_git_repo() else None
    if registry:
        registry.finalize(task_id)
    connection = database()
    connection.delete_active_task(task_id)
    connection.close()
    delete_active_state(state_dir())


def assert_active_branch(record: dict) -> str:
    branch = current_branch()
    expected = record["git"]["branch"]
    if branch != expected:
        raise WorkflowError(f"任务启动于分支 {expected}，当前分支为 {branch}；请切回原分支")
    return branch


def get_attempt(branch: str) -> dict | None:
    try:
        return read_model().attempt(branch)
    except ReadModelError as exc:
        raise WorkflowError(str(exc)) from exc


def stable_write_context() -> tuple[dict, str]:
    record = read_active()
    branch = assert_active_branch(record)
    default = branch_policy()["default_branch"]
    if branch != default or record["git"]["track"] != "stable":
        raise WorkflowError(f"项目资料只能在 {default} 的 stable 活动任务中更新")
    return record, branch


def _next_auto_task_id() -> str:
    date = datetime.now(resolve_timezone(config()["timezone"])).strftime("%Y%m%d")
    prefix = f"{date}_task_"
    connection = database()
    try:
        used = connection.task_ids_like(prefix)
    finally:
        connection.close()
    for index in range(1, 1000):
        candidate = f"{prefix}{index:03d}"
        if candidate not in used:
            return candidate
    raise WorkflowError("当天的自动任务编号已用尽")


def start_task(args: argparse.Namespace) -> dict:
    registry = registry_for(ROOT)
    self_reserved: tuple[str, str] | None = None
    if not args.task_id and not registry:
        args.task_id = _next_auto_task_id()
    reserved = registry.task(args.task_id) if registry else None
    if registry and reserved is None:
        # Internal stable operations (for example catalog ingest) use the same
        # authority as explicit starts. Public explicit IDs are rejected earlier.
        if current_branch() != "main" or args.track not in {None, "stable"}:
            raise WorkflowError("探索任务应从主工作树通过 start 自动建树")
        day = datetime.now(resolve_timezone(config()["timezone"])).strftime("%Y%m%d")
        reserved = registry.reserve(ROOT, day, track="stable")
        self_reserved = (reserved["task_id"], reserved["token"])
        args.task_id = reserved["task_id"]
        try:
            registry.bind(ROOT, args.task_id, reserved["token"])
        except Exception:
            multi_worktree.release_unstarted_if_absent(registry, ROOT, *self_reserved)
            raise
    try:
        return _start_task_body(args, registry, reserved)
    except Exception:
        if registry and self_reserved is not None:
            try:
                multi_worktree.release_unstarted_if_absent(registry, ROOT, *self_reserved)
            except Exception:
                pass
        raise


def _start_task_body(args: argparse.Namespace, registry, reserved) -> dict:
    if active_row() is not None and not (reserved and reserved["status"] == "starting" and not json.loads(reserved["state_json"]).get("record")):
        raise WorkflowError("已有活动任务，请先执行 status/end")
    if not TASK_ID_RE.fullmatch(args.task_id) and not (registry and re.fullmatch(r"\d{8}-\d{3,}", args.task_id)):
        raise WorkflowError("task_id 必须为 YYYYMMDD_<slug>_NNN")
    original_branch = current_branch()
    classification = classify_branch(original_branch)
    requested_track, requested_topic = args.track, args.topic
    check_repository(raise_on_error=True, include_catalog_consistency=False)
    connection = database()
    try:
        resource_baseline = catalog_consistency_issues(ROOT, [decode_item(i) for i in connection.catalog_items()], connection.catalog_folders())
    finally:
        connection.close()
    hard = [i["message"] for i in resource_baseline if i["hard"]]
    if hard:
        raise WorkflowError("资料完整性检查失败：" + "；".join(hard))
    try:
        deliverable = normalize_references(getattr(args, "deliverable", None))
    except ValueError as exc:
        raise WorkflowError(str(exc)) from exc
    created_branch = False
    initialize_attempt = False
    head_result = run_git(["rev-parse", "--verify", "HEAD"], check=False)
    base_head = head_result.stdout.strip() if head_result.returncode == 0 else None
    if classification["kind"] == "stable":
        requested_track = requested_track or "stable"
        if requested_track == "stable":
            if requested_topic:
                raise WorkflowError("stable 任务不能使用 --topic")
        else:
            if not base_head:
                raise WorkflowError("首次探索前需要先完成一个 stable 周期并建立 Git 基线提交")
            if not requested_topic or not TOPIC_RE.fullmatch(requested_topic):
                raise WorkflowError("探索 topic 只能使用小写字母、数字和连字符")
            dirty = git_dirty_paths()
            if dirty:
                raise WorkflowError("自动创建探索分支前工作树必须干净: " + ", ".join(dirty))
            assert_main_matches_origin()
            branch = f"{requested_track}/{requested_topic}"
            if ref_exists(f"refs/heads/{branch}") or ref_exists(f"refs/remotes/origin/{branch}") or get_attempt(branch):
                raise WorkflowError(f"探索分支或记录已存在: {branch}")
            run_git(["switch", "-c", branch])
            invalidate_fingerprint_cache()
            created_branch = True
            classification = classify_branch(branch)
    elif classification["kind"] == "exploration":
        requested_track = requested_track or classification["track"]
        if requested_track != classification["track"] or (requested_topic and requested_topic != classification["topic"]):
            raise WorkflowError(f"start 参数与当前探索分支 {original_branch} 不一致")
        attempt = get_attempt(original_branch)
        initialize_attempt = attempt is None
    else:
        raise WorkflowError(f"不支持在分支 {original_branch} 启动任务")
    branch = current_branch()
    kind = getattr(args, "kind", None) or "code"
    acceptance = [item for item in (getattr(args, "acceptance", None) or []) if item is not None]
    record = {
        "version": 2,
        "task_id": args.task_id,
        "started_at": timestamp(),
        "declaration": {"kind": kind, "scope": args.scope,
                        "acceptance": acceptance, "task_size": args.task_size, "git_commit": args.git_commit,
                        "verification_profile": args.verification_profile,
                        "deliverable": deliverable},
        "resource_baseline": resource_baseline,
        "baseline": snapshot(),
        "git": {"is_repo": True, "dirty_paths": git_dirty_paths(), "head": base_head,
                "branch": branch, "base_branch": branch_policy()["default_branch"], "base_head": base_head,
                "track": classification["track"], "topic": classification["topic"]},
    }
    events = [emit("task.started", branch=branch, task_id=args.task_id,
                   payload={**record["declaration"], "resource_baseline": resource_baseline})]
    if classification["kind"] == "exploration" and (created_branch or initialize_attempt):
        events.append(emit("attempt.started", branch=branch, task_id=args.task_id, payload={
            "attempt_id": reserved["workflow_id"] if reserved else args.task_id,
            "track": classification["track"], "topic": classification["topic"],
            "base_commit": base_head, "source_task_id": args.task_id,
        }))
    elif classification["kind"] == "exploration":
        attempt = get_attempt(branch)
        if attempt and attempt["state"] != "active":
            events.append(emit("attempt.state_changed", branch=branch, task_id=args.task_id, payload={
                "attempt_id": attempt["attempt_id"], "state": "active",
            }))
    try:
        record["pending_start"] = events
        save_active(record, phase="starting")
        persist(events)
        record.pop("pending_start", None)
        save_active(record, phase="active")
    except Exception as exc:
        # If the sidecar was never created, there is nothing recoverable to replay.
        # Only undo our untouched, newly created branch in that narrow case.
        if created_branch and not (state_dir() / "active-task.json").exists():
            if current_branch() == branch and not git_dirty_paths() and run_git(["rev-parse", "HEAD"]).stdout.strip() == base_head:
                run_git(["switch", original_branch])
                run_git(["branch", "-D", branch])
                raise WorkflowError(f"启动失败，已恢复原分支：{exc}") from exc
        raise WorkflowError(f"启动未完成：{exc}；保留恢复记录，请运行 task recover 后继续") from exc
    result = {"task_id": args.task_id, "started_at": record["started_at"], "branch": branch, "track": classification["track"]}
    if registry:
        task = registry.task(result["task_id"])
        if task:
            result.update(
                workflow_id=task["workflow_id"],
                worktree=task["path"],
                entrypoint=str(Path(registry.setting("primary_root")) / "workflow-monitor.exe"),
            )
    return result


def task_status() -> dict:
    registry = registry_for(ROOT)
    row = registry.active(ROOT) if registry else None
    if row and row["status"] in {"paused", "blocked"}:
        return {"active": True, "task_id": row["task_id"], "state": row["status"], "branch": row["branch"], "next": "task resume", "checks": check_repository()}
    row = active_row()
    if row is None:
        return {"active": False, "checks": check_repository()}
    record = read_active()
    branch = assert_active_branch(record)
    return {
        "active": True, "task_id": record["task_id"], "started_at": record["started_at"],
        "branch": branch, "track": record["git"]["track"],
        "changed_paths": changed(record["baseline"], snapshot(record.get("baseline"))),
        "checkpoint_recorded": record["state_updated"], "state_updated": record["state_updated"],
        "missing_updates": [] if record["state_updated"] else ["task checkpoint"],
        "checks": check_repository(),
    }


def task_recover(args: argparse.Namespace) -> dict:
    registry = registry_for(ROOT)
    if registry:
        row = registry.active(ROOT)
        if row:
            state = multi_worktree.decode_state(row)
            if row["status"] in {"paused", "blocked"}:
                return {"task_id": row["task_id"], "phase": row["status"], "next": "task resume"}
            save_active_state(state_dir(), state["record"], state_updated=state.get("checkpoint_recorded", False), phase=row["status"], finish=state.get("finish"))
    try:
        state = load_active_state(state_dir())
    except ActiveTaskError as exc:
        raise WorkflowError(str(exc)) from exc
    if state is None:
        row = active_row()
        if row is None:
            raise WorkflowError("没有可恢复的活动任务")
        record = json.loads(row["record_json"])
        save_active_state(
            state_dir(), record, state_updated=bool(row["state_updated"]),
            phase="active",
        )
        state = load_active_state(state_dir())
    assert state is not None
    record = state["record"]
    restore_active_row(database_path(), state_dir(), force=True)
    events = load_events(journal_path())
    finished = [
        event for event in events
        if event.get("task_id") == record["task_id"] and event["event_type"] == "task.finished"
    ]
    if args.skip_auto_commit:
        if not args.reason:
            raise WorkflowError("--skip-auto-commit 必须同时提供 --reason")
        if state["phase"] != "finishing" and not finished:
            raise WorkflowError("只有完成事件已写入但自动提交未完成时才能跳过自动提交")
        pending = state.get("finish") or {}
        if pending.get("events"):
            persist(pending["events"])
        persist([emit(
            "task.recovery.recorded", branch=record["git"]["branch"],
            task_id=record["task_id"], payload={
                "action": "skip-auto-commit", "reason": args.reason,
            },
        )])
        delete_active(record["task_id"])
        return {
            "status": "recovered",
            "task_id": record["task_id"],
            "auto_commit": "skipped",
            "reason": args.reason,
        }
    if record.get("pending_report"):
        persist(record.pop("pending_report"))
        save_active(record, state_updated=1)
    if state["phase"] == "starting":
        if record.get("pending_start"):
            persist(record.pop("pending_start"))
            events = load_events(journal_path())
        if not any(
            event.get("task_id") == record["task_id"] and event["event_type"] == "task.started"
            for event in events
        ):
            event = emit(
                "task.started", branch=record["git"]["branch"], task_id=record["task_id"],
                payload=record["declaration"],
                event_id=hashlib.sha256(
                    f"{record['task_id']}:recovered-start".encode("utf-8")
                ).hexdigest()[:32],
            )
            persist([event])
        save_active(
            record, state_updated=int(state["state_updated"]),
            phase="active",
        )
        state["phase"] = "active"
    suggestion = (
        "使用与首次请求完全相同的参数重新运行 end；若自动提交持续失败，运行 "
        "task recover --skip-auto-commit --reason <原因>"
        if state["phase"] == "finishing"
        else "继续当前任务；写入后运行 fast，结束前运行 full，再运行 end"
    )
    return {
        "status": "recovered",
        "task_id": record["task_id"],
        "phase": state["phase"],
        "branch": record["git"]["branch"],
        "next_safe_action": suggestion,
    }


def task_abandon(args: argparse.Namespace) -> dict:
    record = read_active(include_suspended=True)
    branch = assert_active_branch(record)
    receipts = [receipt_summary(item) for item in load_test_receipts(ROOT, record["task_id"])]
    event = emit(
        "task.finished", branch=branch, task_id=record["task_id"],
        event_id=hashlib.sha256(
            f"{record['task_id']}:abandoned".encode("utf-8")
        ).hexdigest()[:32],
        payload={
            "evidence": "",
            "result": "abandoned",
            "note": args.reason,
            "verification": receipts,
        },
    )
    persist([event])
    clear_test_receipts(ROOT, record["task_id"])
    delete_active(record["task_id"])
    return {
        "status": "abandoned",
        "task_id": record["task_id"],
        "reason": args.reason,
        "files_preserved": True,
        "branch_preserved": branch,
    }


def task_finish_preflight(
    record: dict,
    *,
    health_errors: list[str] | None = None,
    checkpoint_override: str | None = None,
    current_snapshot: dict | None = None,
    result: str = "completed",
) -> dict:
    task_id = record["task_id"]
    task_events = [event for event in load_events(journal_path()) if event.get("task_id") == task_id]
    record_invocation_baseline(record.get("baseline"))
    current = current_snapshot if current_snapshot is not None else snapshot(record.get("baseline"))
    paths = changed(record["baseline"], current)
    return assemble_finish_preflight(
        ROOT,
        record,
        task_events,
        changed_paths=paths,
        health_errors=check_repository(include_catalog_consistency=False) if health_errors is None else health_errors,
        checkpoint_override=checkpoint_override,
        result=result,
    )


def _staged_changed_paths() -> list[str]:
    fields = run_git(["diff", "--cached", "--name-status", "-z", "--"]).stdout.split("\0")
    paths: list[str] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if not status:
            continue
        count = 2 if status.startswith(("R", "C")) else 1
        changed = fields[index:index + count]
        index += count
        if status[0] in {"A", "M", "R", "C", "T"} and changed:
            paths.append(changed[-1])
    return paths


_DIFF_HUNK_START = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _added_diff_lines(diff: str):
    """Yield destination line numbers and content from a zero-context diff."""
    destination_line: int | None = None
    for line in diff.splitlines():
        hunk = _DIFF_HUNK_START.match(line)
        if hunk:
            destination_line = int(hunk.group(1))
        elif destination_line is None:
            continue
        elif line.startswith("+"):
            yield destination_line, line[1:]
            destination_line += 1
        elif line.startswith("-"):
            continue
        elif line.startswith(" "):
            destination_line += 1
        else:
            destination_line = None


def check_staged_privacy() -> None:
    """Check added lines with NUL-safe paths and report their destination lines."""
    findings: set[str] = set()
    paths = _staged_changed_paths()
    for path in paths:
        if re.search(r"(?i)(?:^|/)(?:\.env(?:\..*)?|id_rsa|id_ed25519|credentials(?:\..*)?|secrets(?:\..*)?)$|\.(?:pem|p12|pfx|key|sqlite3?|db)$", path):
            findings.add(f"{path}: sensitive_filename")
        pathspec = ":(literal)" + path
        diff = run_git([
            "diff", "--cached", "--no-ext-diff", "--no-color", "--unified=0",
            "--", pathspec,
        ]).stdout
        changed_lines: dict[int, str] = {}
        for line_number, added in _added_diff_lines(diff):
            changed_lines[line_number] = added
            for category in added_line_categories(added, path):
                findings.add(f"{path}:{line_number}: {category}")
        if path.lower().endswith(".json") and changed_lines:
            staged = run_git(["show", f":./{path}"], check=False)
            if staged.returncode == 0:
                findings.update(
                    f"{path}:{line_number}: {category}"
                    for line_number, category in added_json_findings(staged.stdout, changed_lines)
                )
    if findings:
        raise WorkflowError("暂存内容包含需要脱敏的信息:\n- " + "\n- ".join(sorted(findings)))


def sanitize_uncommitted_events(base_ref: str | None = None, *, apply: bool = False) -> dict:
    """Redact event additions relative to a trusted ref without touching its history."""
    ref = clean_text(base_ref or branch_policy()["default_branch"], "基线分支", 300)
    assert ref is not None
    verified_ref = run_git(["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"], check=False)
    if verified_ref.returncode != 0:
        raise WorkflowError("找不到指定的已提交基线分支或提交")

    relative_journal = journal_path().relative_to(ROOT).as_posix()
    base_result = run_git(["show", f"{verified_ref.stdout.strip()}:{relative_journal}"], check=False)
    if base_result.returncode != 0:
        raise WorkflowError("指定基线中没有维护事件账本")

    def parse_journal(document: str) -> list[dict]:
        result = []
        try:
            for line_number, line in enumerate(document.splitlines(), 1):
                if line.strip():
                    result.append(validate_event(json.loads(line), line=line_number))
        except (ValueError, StoreError) as exc:
            raise WorkflowError("事件账本无法解析；未执行脱敏迁移") from exc
        return result

    baseline = parse_journal(base_result.stdout)
    head_result = run_git(["show", f"HEAD:{relative_journal}"], check=False)
    if head_result.returncode != 0:
        raise WorkflowError("当前 HEAD 中没有维护事件账本")
    committed = parse_journal(head_result.stdout)
    current = load_events(journal_path())
    baseline_by_id = {event["event_id"]: event for event in baseline}
    committed_by_id = {event["event_id"]: event for event in committed}
    current_by_id = {event["event_id"]: event for event in current}
    for event_id, event in baseline_by_id.items():
        existing = current_by_id.get(event_id)
        if existing is None or canonical_json(existing) != canonical_json(event):
            raise WorkflowError("当前账本缺少或修改了基线事件；拒绝覆盖历史记录")

    sanitized_ids: list[str] = []
    output_events: list[dict] = []
    for event in current:
        candidate = json.loads(canonical_json(event))
        if event["event_id"] not in baseline_by_id:
            if event["event_id"] in committed_by_id:
                if added_line_categories(canonical_json(event), relative_journal):
                    raise WorkflowError("已提交的分支事件包含隐私值；拒绝改写历史事件，请使用专门的历史迁移流程")
            else:
                candidate["payload"] = sanitize_public_payload(candidate["payload"])
                if canonical_json(candidate) != canonical_json(event):
                    sanitized_ids.append(event["event_id"])
        output_events.append(candidate)

    if not sanitized_ids:
        return {"sanitized": False, "base_ref": ref,
                "message": "基线之后的事件无需脱敏；账本和暂存区未更改。"}

    task_id = None
    try:
        task_id = read_active()["task_id"]
    except Exception:
        pass
    output_events.append(emit(
        "privacy.events_sanitized", branch=current_branch(), task_id=task_id,
        payload={"base_ref": ref, "event_ids": sorted(sanitized_ids),
                 "event_count": len(sanitized_ids),
                 "note": "已脱敏基线之后的未发布事件内容；事件标识和非敏感证据保持不变。"},
    ))

    # Validate every rewritten addition before writing anything; errors never echo values.
    for event in output_events:
        if event["event_id"] in baseline_by_id:
            continue
        line = canonical_json(event)
        if added_line_categories(line, relative_journal):
            raise WorkflowError("脱敏后的新增事件仍触发隐私扫描；未更改账本")

    if not apply:
        return {"sanitized": False, "preview": True, "base_ref": ref,
                "event_count": len(sanitized_ids), "event_ids": sorted(sanitized_ids),
                "next": "审阅受影响事件后，使用相同基线并添加 --apply 执行迁移。"}

    path = journal_path()
    descriptor, temp_name = tempfile.mkstemp(prefix="events-sanitized-", suffix=".jsonl", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            for event in output_events:
                handle.write(canonical_json(event) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        atomic_replace(temp_name, path)
    finally:
        safe_unlink(temp_name, ignore_errors=True)
    run_git(["add", "--", relative_journal])
    return {"sanitized": True, "base_ref": ref, "event_count": len(sanitized_ids),
            "event_ids": sorted(sanitized_ids), "audit_event_added": True,
            "staged_path": relative_journal,
            "next": "审阅脱敏差异并运行 pre-commit 隐私检查；仅用 squash 集成，避免带入旧分支提交对象。"}


def pre_commit_check(finish_record: dict | None = None, *, current_snapshot: dict | None = None) -> None:
    if finish_record is None:
        check_repository(raise_on_error=True)
    else:
        durable = read_active()
        finish = durable.get("finish") or {}
        record_invocation_baseline(durable.get("baseline"))
        if (durable.get("recovery_phase") != "finishing" or durable["task_id"] != finish_record["task_id"]
                or finish.get("workspace_fingerprint") != work_content_fingerprint(ROOT, baseline=durable.get("baseline"))):
            raise WorkflowError("自动提交的任务收尾凭据缺失或工作内容已变化；请检查后恢复")
        assert_active_branch(durable)
        gate = task_finish_preflight(durable, current_snapshot=current_snapshot, result=finish["values"]["result"])
        if gate["blockers"]:
            raise WorkflowError("自动提交门禁失败：" + "；".join(i["message"] for i in gate["blockers"]))
    check_staged_privacy()
    if active_row() is not None:
        record = read_active()
        assert_active_branch(record)


def install_git_hook(force: bool = False) -> str:
    ensure_lean_resource_directories(ROOT)
    connection = database()
    connection.close()
    if not is_git_repo():
        return "非 Git 仓库，已初始化数据库并跳过 pre-commit 安装"
    configured = run_git(["config", "--local", "--get", "core.hooksPath"], check=False).stdout.strip()
    registry = registry_for(ROOT)
    if registry and registry.setting("unified"):
        shared = multi_worktree.repository_context(ROOT).shared_dir / "hooks"
        if configured != shared.as_posix():
            multi_worktree.install_shared_hooks(ROOT)
        installation = resolve_installation_path(ROOT)
        if not installation.exists():
            write_json(installation, installation_record(ROOT, __version__))
        return f"已连接共享提交检查，并初始化 SQLite: {database_path()}"
    if configured and configured != TRACKED_HOOKS_DIR and not force:
        raise WorkflowError(f"本仓库已有 core.hooksPath={configured}；使用 --force 前请先人工合并")
    hook = ROOT / TRACKED_HOOKS_DIR / "pre-commit"
    content = HOOK_TEMPLATE
    if hook.exists():
        old = hook.read_text(encoding="utf-8", errors="replace")
        if old != content and MANAGED_HOOK_MARKER not in old and not force:
            raise WorkflowError("已有非本工作流管理的 pre-commit；使用 --force 前请先人工合并")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(content, encoding="utf-8", newline="\n")
    try:
        hook.chmod(0o755)
    except OSError:
        pass
    if configured != TRACKED_HOOKS_DIR:
        run_git(["config", "--local", "core.hooksPath", TRACKED_HOOKS_DIR])
    installation = resolve_installation_path(ROOT)
    if not installation.exists():
        write_json(installation, installation_record(ROOT, __version__))
    return f"已启用仓库内 pre-commit，并初始化 SQLite: {database_path()}"


def auto_commit(
    record: dict,
    paths: list[str],
    result: str,
    message: str | None,
    *,
    current_snapshot: dict | None = None,
) -> dict:
    declaration, cfg = record["declaration"], config()["git_auto_commit"]
    mode = declaration["git_commit"]
    eligible = cfg.get("enabled", True) and (
        declaration["task_size"] in cfg.get("eligible_task_sizes", ["large"])
        or record["git"]["track"] != "stable"
        or mode == "always"
        or bool(message)
    )
    if mode == "never" or not eligible:
        return {"status": "not-requested"}
    overlap = sorted(set(paths) & set(record["git"]["dirty_paths"]))
    if overlap:
        detail = "任务修改了启动前已脏文件: " + ", ".join(overlap)
        if mode == "always":
            raise WorkflowError(detail)
        return {"status": "skipped", "reason": detail}
    commit_paths = []
    for path in paths:
        if path.startswith(".project_hooks/"):
            continue
        # Baseline snapshots can retain a short-lived ignored test artifact after
        # its producer has already cleaned it.  A temporary index starts at HEAD,
        # so an absent, never-tracked path cannot be staged and must be ignored.
        # Paths tracked by HEAD stay eligible so real file deletions are committed.
        exists = (ROOT / path).exists()
        tracked = run_git(["cat-file", "-e", f"HEAD:{path}"], check=False).returncode == 0
        if exists or tracked:
            commit_paths.append(path)
    if not commit_paths:
        return {"status": "skipped", "reason": "没有任务归属文件"}
    git_dir = Path(run_git(["rev-parse", "--git-dir"]).stdout.strip())
    if not git_dir.is_absolute():
        git_dir = (ROOT / git_dir).resolve()
    temp_dir = Path(tempfile.mkdtemp(prefix="project-hooks-index-"))
    env, temp_index = os.environ.copy(), temp_dir / "index"
    env["GIT_INDEX_FILE"] = str(temp_index)
    try:
        if run_git(["rev-parse", "--verify", "HEAD"], check=False).returncode == 0:
            run_git(["read-tree", "HEAD"], env=env)
        else:
            run_git(["read-tree", "--empty"], env=env)
        run_git(["add", "-A", "--", *commit_paths], env=env)
        staged = run_git(["diff", "--cached", "--name-only"], env=env).stdout.splitlines()
        if not staged:
            return {"status": "skipped", "reason": "任务路径没有可提交差异"}
        commit_message = message or f"maint({declaration['kind']}): {record['task_id']}"
        durable = read_active()
        pre_commit_check(
            record if (durable.get("finish") or {}).get("workspace_fingerprint") else None,
            current_snapshot=current_snapshot,
        )
        completed = run_git(
            ["-c", "core.hooksPath=.git/no-hooks", "commit", "-m", commit_message],
            env=env, check=False,
        )
        if completed.returncode != 0:
            raise WorkflowError("自动提交失败: " + (completed.stderr or completed.stdout).strip())
        run_git(["reset", "--quiet", "HEAD", "--", *staged])
        return {"status": "committed", "commit": run_git(["rev-parse", "HEAD"]).stdout.strip(),
                "message": commit_message, "paths": staged, "result": result}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _base_active_record(record: dict) -> dict:
    return {
        key: value for key, value in record.items()
        if key not in {"state_updated", "recovery_phase", "finish"}
    }


def _finish_signature(args: argparse.Namespace) -> str:
    values = {
        name: getattr(args, name, None)
        for name in (
            "task_id", "result", "note",
            "evidence", "commit_message", "attempt_state", *STATE_ARGUMENTS, "next",
            "hypothesis", "progress", "conclusion", "clear", "deliverable",
        )
    }
    return hashlib.sha256(canonical_json(values).encode("utf-8")).hexdigest()


def _fixed_finish_event_ids(task_id: str, events: list[dict]) -> None:
    registry = registry_for(ROOT)
    operation = ""
    if registry:
        task = registry.task(task_id)
        operation = ":" + str(task["revision"])
    for index, event in enumerate(events):
        material = f"{task_id}{operation}:finish:{index}:{event['event_type']}"
        event["event_id"] = hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def finish_task(args: argparse.Namespace) -> dict:
    record = read_active()
    record_invocation_baseline(record.get("baseline"))
    if args.task_id is None:
        args.task_id = record["task_id"]
    if args.task_id != record["task_id"]:
        raise WorkflowError(f"活动任务是 {record['task_id']}，不是 {args.task_id}")
    branch = assert_active_branch(record)
    if getattr(args, "check_only", False):
        return task_finish_preflight(record, result=getattr(args, "result", None) or "completed")
    signature = _finish_signature(args)
    pending_finish = record.get("finish") if record.get("recovery_phase") == "finishing" else None
    if pending_finish is not None:
        if pending_finish.get("signature") != signature:
            raise WorkflowError(
                "该任务正在重试 end，参数与首次结束请求不同；请使用相同参数重试，"
                "或运行 task recover --skip-auto-commit --reason <原因>"
            )
        events = pending_finish["events"]
        finish_values = pending_finish["values"]
        persist(events)
        snap = snapshot(record.get("baseline"))
        paths = changed(record["baseline"], snap)
        report = {
            "task_id": args.task_id,
            "started_at": record["started_at"],
            "finished_at": pending_finish["finished_at"],
            **finish_values,
            "changed_paths": paths,
        }
        report["git"] = auto_commit(record, paths, finish_values["result"], args.commit_message, current_snapshot=snap)
        clear_test_receipts(ROOT, args.task_id)
        delete_active(args.task_id)
        return report
    args.result = getattr(args, "result", None) or "completed"
    previous_step = next((e["payload"]["current_step"] for e in reversed(load_events(journal_path()))
                          if e.get("task_id") == record["task_id"] and e["event_type"] == "task.checkpointed"
                          and "current_step" in e["payload"]), None)
    if not getattr(args, "note", None):
        args.note = getattr(args, "current_step", None) or getattr(args, "status", None) or previous_step or "已完成"
    if args.result == "blocked" and (not getattr(args, "blocker", None) or not getattr(args, "next", None)):
        raise WorkflowError("blocked 必须填写 --blocker 原因和 --next 恢复条件")
    from . import commands as runtime
    from .reporting import report
    from ...infrastructure.system.automatic_verification import run_missing
    if not getattr(args, "current_step", None) and "current_step" not in (getattr(args, "clear", None) or []):
        args.current_step = getattr(args, "status", None) or previous_step or args.note
    report(runtime, args)
    # The report owns the final checkpoint, so finish must not write it again.
    record = read_active()
    if registry_for(ROOT) and (args.result == "blocked" or getattr(args, "attempt_state", None) == "paused"):
        attempt = get_attempt(branch) if record["git"]["track"] != "stable" else None
        pause_next = getattr(args, "next", None) or (
            [getattr(args, "next_step", None) or attempt["next_step"]]
            if (getattr(args, "next_step", None) or (attempt and attempt.get("next_step")))
            else None
        )
        return multi_worktree.change_lifecycle(
            ROOT,
            record["task_id"],
            "blocked" if args.result == "blocked" else "paused",
            reason=getattr(args, "blocker", None) or getattr(args, "progress", None) or args.note,
            evidence=getattr(args, "evidence", None),
            next_steps=pause_next,
        )
    snap = snapshot(record.get("baseline"))
    inspection = task_finish_preflight(
        record, current_snapshot=snap, result=args.result,
    )
    non_test = [item for item in inspection["blockers"] if not item["code"].startswith("VERIFICATION_")]
    attempt = get_attempt(branch) if record["git"]["track"] != "stable" else None
    effective_attempt_state = getattr(args, "attempt_state", None)
    if attempt and not effective_attempt_state:
        if args.result == "completed":
            effective_attempt_state = "validated"
        elif args.result in {"failed", "indeterminate"}:
            effective_attempt_state = "inconclusive"
    if attempt:
        if not effective_attempt_state and args.result != "blocked":
            non_test.append({"message": "探索任务结束必须填写 attempt_state"})
        elif effective_attempt_state == "paused":
            has_progress = bool(attempt.get("progress") or getattr(args, "progress", None) or getattr(args, "note", None))
            has_next = bool(attempt.get("next_step") or getattr(args, "next_step", None) or getattr(args, "next", None))
            if not has_progress or not has_next:
                non_test.append({"message": "暂停需要 progress/note 说明原因及 next_step/next 恢复条件"})
    elif effective_attempt_state:
        non_test.append({"message": "stable 任务不能使用 --attempt-state"})
    if non_test:
        raise WorkflowError("；".join(item["message"] + ("；" + item["next_action"] if item.get("next_action") else "") for item in non_test))
    try:
        ran_logs = run_missing(ROOT, record["task_id"], config(), inspection["verification"]) if args.result != "blocked" else []
    except RuntimeError as exc:
        raise WorkflowError(str(exc)) from exc
    events: list[dict] = []
    if ran_logs:
        invalidate_fingerprint_cache()
        record_invocation_baseline(record.get("baseline"))
        check_repository(raise_on_error=True, include_catalog_consistency=False)
        snap = snapshot(record.get("baseline"))
        preflight = task_finish_preflight(
            record,
            current_snapshot=snap,
            result=args.result,
        )
    else:
        preflight = inspection
    if preflight["blockers"]:
        details = "；".join(
            f"[{item['code']}] {item['message']}"
            + (f"；请运行：{item['next_action']}" if item.get("next_action") else "")
            for item in preflight["blockers"]
        )
        raise WorkflowError(details)
    inferred = preflight["inferred"]
    paths = changed(record["baseline"], snap)
    verification = preflight["verification"]
    if attempt and effective_attempt_state:
        archive = f"archive/{branch}" if effective_attempt_state in {"negative", "inconclusive", "paused"} else None
        events.append(emit("attempt.state_changed", branch=branch, task_id=args.task_id, payload={
            "attempt_id": attempt["attempt_id"], "state": effective_attempt_state, "archive_branch": archive,
        }))
    evidence = "; ".join(args.evidence or [])
    events.append(emit("task.finished", branch=branch, task_id=args.task_id, payload={
        "evidence": evidence, "result": args.result,
        "note": args.note,
        "verification": verification["accepted"],
        "pending_resources": preflight["pending_resources"],
        "verification_problems": verification["problems"],
        "resource_blockers": preflight["facts"]["resource_blockers"] if args.result == "blocked" else [],
        "blocker": getattr(args, "blocker", None), "recovery_conditions": args.next or [],
    }))
    _fixed_finish_event_ids(args.task_id, events)
    finished_at = timestamp()
    finish_values = {
        "result": args.result,
        "main_goal": inferred["main_goal"],
        "note": args.note,
        "attempt_state": effective_attempt_state,
        "verification": verification["accepted"],
        "pending_resources": preflight["pending_resources"],
        "verification_problems": verification["problems"],
        "resource_blockers": preflight["facts"]["resource_blockers"] if args.result == "blocked" else [],
        "blocker": getattr(args, "blocker", None), "recovery_conditions": args.next or [],
    }
    finish_state = {
        "signature": signature,
        "events": events,
        "values": finish_values,
        "finished_at": finished_at,
        "workspace_fingerprint": work_content_fingerprint(ROOT, baseline=record.get("baseline")),
    }
    save_active(
        _base_active_record(record),
        state_updated=int(record["state_updated"]),
        phase="finishing",
        finish=finish_state,
    )
    persist(events)
    jpath = journal_path()
    if jpath.is_file():
        jstat = jpath.stat()
        jentry = {"size": jstat.st_size, "mtime_ns": jstat.st_mtime_ns}
        if jstat.st_size <= 8 * 1024 * 1024:
            jentry["sha256"] = sha256(jpath)
        snap[jpath.relative_to(ROOT).as_posix()] = jentry
    paths = changed(record["baseline"], snap)
    report = {"task_id": args.task_id, "started_at": record["started_at"], "finished_at": finished_at,
              **finish_values,
              "changed_paths": paths}
    report["git"] = auto_commit(record, paths, args.result, args.commit_message, current_snapshot=snap)
    clear_test_receipts(ROOT, args.task_id)
    delete_active(args.task_id)
    return report


def branch_status() -> dict:
    branch, active = current_branch(), None
    row = active_row()
    if row:
        record = read_active()
        active = {"task_id": record["task_id"], "started_branch": record["git"]["branch"],
                  "branch_matches": record["git"]["branch"] == branch}
    attempt = get_attempt(branch)
    return {"branch": branch, "classification": classify_branch(branch), "attempt": attempt,
            "active_task": active, "policy": branch_policy()}


def assert_no_active_task() -> None:
    if active_row() is not None:
        raise WorkflowError("该命令要求没有活动任务；请先完成当前生命周期")


def assert_clean_worktree() -> None:
    dirty = git_dirty_paths()
    if dirty:
        raise WorkflowError("工作树必须干净: " + ", ".join(dirty))


def has_finished_receipt(branch: str, attempt_state: str) -> bool:
    connection = database()
    found = connection.has_finished_receipt(branch, attempt_state)
    connection.close()
    return found


def attempt_pr_summary(attempt: dict, events: list[dict] | None = None) -> str:
    goal = str(attempt.get("goal") or "").strip()
    if goal:
        return goal
    events = events if events is not None else load_events(journal_path())
    starts = [
        event for event in events
        if event["event_type"] == "attempt.started"
        and (
            event.get("payload", {}).get("attempt_id") == attempt.get("attempt_id")
            or event.get("branch") == attempt.get("branch")
        )
    ]
    if starts:
        source_task_id = starts[-1].get("payload", {}).get("source_task_id") or starts[-1].get("task_id")
        source = next(
            (
                event for event in events
                if event["event_type"] == "task.started" and event.get("task_id") == source_task_id
            ),
            None,
        )
        scope = str((source or {}).get("payload", {}).get("scope") or "").strip()
        if scope:
            return scope
    return str(attempt.get("topic") or attempt.get("branch") or "exploration").strip()


def prepare_pr() -> dict:
    assert_no_active_task()
    check_repository(raise_on_error=True)
    assert_clean_worktree()
    branch = current_branch()
    attempt = get_attempt(branch)
    if classify_branch(branch)["kind"] != "exploration" or not attempt:
        raise WorkflowError("prepare-pr 只能在有效探索分支运行")
    if attempt["state"] != "validated":
        raise WorkflowError("只有 validated 尝试可以准备 PR")
    if not has_finished_receipt(branch, "validated"):
        raise WorkflowError("缺少 validated 生命周期回执")
    assert_main_matches_origin()
    default = branch_policy()["default_branch"]
    if run_git(["merge-base", "--is-ancestor", default, "HEAD"], check=False).returncode != 0:
        raise WorkflowError(f"探索分支未基于最新 {default}")
    summary = attempt_pr_summary(attempt)
    evidence_lines = "\n".join(f"- {item}" for item in (attempt.get("evidence") or []) if item) or "- （无额外书面证据）"
    body = (f"## Summary\n\n{summary}\n\n## Evidence\n\n{evidence_lines}"
            "\n\n## Integration\n\n- [ ] User explicitly confirmed merge\n- Merge method: Squash\n")
    return {"ready": True, "branch": branch, "base": default, "merge_method": "squash_pr",
            "requires_user_confirmation": True, "pr": {"title": f"[{attempt['track']}] {attempt['topic']}", "body": body},
            "network_actions_performed": False}


def archive_validated_exploration(
    branch_ref: str,
    *,
    cleanup: bool = False,
    confirmed: bool = False,
) -> dict:
    preview_only = cleanup and not confirmed
    if not preview_only:
        record = read_active()
        current = assert_active_branch(record)
        default = branch_policy()["default_branch"]
        if current != default or record["git"]["track"] != "stable":
            raise WorkflowError(f"成功探索归档必须在 {default} 的 stable 活动任务中运行")
    registry = registry_for(ROOT)
    if registry and registry.setting("unified"):
        workflow = next((item for item in registry.workflows()
                         if branch_ref in {item["branch"], "archive/" + item["branch"], item["archive_branch"]}), None)
        if workflow and workflow["workflow_id"] != "main":
            from ...infrastructure.system.workflow_views import close_workflow, closure_preview, primary_root
            preview = closure_preview(primary_root(ROOT), registry, workflow["workflow_id"], cleanup)
            if preview.get("verdict") != "validated":
                state = preview.get("verdict") or "无有效探索记录"
                raise WorkflowError(f"成功归档仅适用于状态为 validated 的探索；当前状态：{state}")
            if preview_only:
                return preview
            return close_workflow(
                ROOT,
                workflow["workflow_id"],
                cleanup=cleanup,
                confirmed=confirmed if cleanup else True,
            )
        if cleanup:
            raise WorkflowError("找不到对应的统一工作流记录，无法执行 --cleanup；请先运行 workflow list --full 核实")
    elif cleanup:
        raise WorkflowError("仅统一工作流模式支持 --cleanup；请先完成 worktree migrate 或手动移除工作树后再归档")

    requested = clean_text(branch_ref, "探索分支", 300)
    assert requested is not None
    classification = classify_branch(requested)
    if classification["kind"] == "exploration":
        source = requested
        target = f"archive/{classification['track']}/{classification['topic']}"
    elif classification["kind"] == "archive":
        source = f"{classification['track']}/{classification['topic']}"
        target = requested
    else:
        raise WorkflowError("参数必须是 research/experiment/sandbox 探索分支或对应 archive 分支")

    source_ref, target_ref = f"refs/heads/{source}", f"refs/heads/{target}"
    has_source, has_target = ref_exists(source_ref), ref_exists(target_ref)
    if not has_source and not has_target:
        raise WorkflowError("找不到该探索分支或其本地 archive 分支")
    if has_source and has_target:
        raise WorkflowError(f"源分支和归档分支同时存在，需先人工消除引用冲突: {target}")

    checked_out: set[str] = set()
    for line in run_git(["worktree", "list", "--porcelain"]).stdout.splitlines():
        if line.startswith("branch refs/heads/"):
            checked_out.add(line.removeprefix("branch refs/heads/"))
    if source in checked_out or target in checked_out:
        raise WorkflowError("探索分支仍被 worktree 检出；先从对应 worktree 切出或移除后重试")

    ref = source if has_source else target
    commit = run_git(["rev-parse", f"{ref}^{{commit}}"]).stdout.strip()
    attempt = get_attempt(source)
    if not attempt or attempt["state"] != "validated":
        state = attempt["state"] if attempt else "无有效探索记录"
        raise WorkflowError(f"成功归档仅适用于状态为 validated 的探索；当前状态：{state}")
    if not has_finished_receipt(source, "validated"):
        raise WorkflowError("探索缺少 validated 结束回执；拒绝归档")

    events = load_events(journal_path())
    validated_records = []
    for event in events:
        payload = event.get("payload") or {}
        if event.get("branch") != source:
            continue
        if (event["event_type"] == "attempt.state_changed"
                and payload.get("attempt_id") == attempt["attempt_id"]
                and payload.get("state") == "validated"):
            validated_records.append(event)
            continue
        if (event["event_type"] != "exploration.recorded"
                or payload.get("result") != "validated"):
            continue
        if payload.get("attempt_id") == attempt["attempt_id"]:
            validated_records.append(event)
            continue
        # Schema v3 exploration records can predate both attempt_id and
        # exploration_id. Accept them only when a same-task validated state
        # transition links the record to this exact attempt; the source-commit
        # check below still verifies its ID.
        record_task_id = event.get("task_id")
        if (payload.get("attempt_id")
                or payload.get("exploration_id") not in {None, source}
                or not record_task_id):
            continue
        linked_validated_transition = any(
            candidate["event_type"] == "attempt.state_changed"
            and candidate.get("branch") == source
            and candidate.get("task_id") == record_task_id
            and (candidate.get("payload") or {}).get("attempt_id") == attempt["attempt_id"]
            and (candidate.get("payload") or {}).get("state") == "validated"
            for candidate in events
        )
        if linked_validated_transition:
            validated_records.append(event)
    if not validated_records:
        raise WorkflowError("缺少 validated 探索记录；拒绝归档")
    validated_record_id = validated_records[-1]["event_id"]

    matching = [event for event in events
                if event["event_type"] == "attempt.archived"
                and event["payload"].get("attempt_id") == attempt["attempt_id"]
                and event["payload"].get("archive_branch") == target]
    if matching:
        return {"archived": True, "already_recorded": True, "source": source,
                "branch": target, "commit": commit, "state": "validated"}

    integration_evidence = git_ops.integration_evidence(
        ROOT, default, ref,
        required_path=journal_path().resolve().relative_to(ROOT).as_posix(),
        required_text=validated_record_id,
    )
    if integration_evidence.get("reason") == "source_record_missing":
        raise WorkflowError("探索分支提交未包含其 validated 探索记录；拒绝归档")
    if integration_evidence["state"] != "merged":
        raise WorkflowError(f"探索分支提交尚未完整包含在 {default} 中；拒绝归档")
    integration = integration_evidence["method"]

    if has_source:
        run_git(["branch", "-m", source, target])
    persist([emit(
        "attempt.archived", branch=source, task_id=record["task_id"],
        payload={"attempt_id": attempt["attempt_id"], "archive_branch": target,
                 "disposition": "validated-integrated", "integrated_commit": commit,
                 "integration": integration,
                 "integration_proof_commit": integration_evidence["proof_commit"]},
    )])
    return {"archived": True, "already_recorded": False, "source": source,
            "branch": target, "commit": commit, "state": "validated",
            "integration": integration,
            "integration_proof_commit": integration_evidence["proof_commit"],
            "next": "结束当前 stable 任务；此命令不推送分支或修改探索判决。"}


def brief_data(branch: str | None = None) -> dict:
    try:
        return read_model().context(branch, include_publication=False, include_branch_attempts=False)
    except ReadModelError as exc:
        raise WorkflowError(str(exc)) from exc


def verification_data(branch: str | None = None) -> dict:
    try:
        return read_model().context(
            branch, include_publication=False, include_branch_attempts=False,
        )
    except ReadModelError as exc:
        raise WorkflowError(str(exc)) from exc


def refresh_session_brief_cache(brief: dict | None = None) -> None:
    try:
        from .agent_output import brief_context, markdown_view
        rendered = markdown_view(brief_context(brief if brief is not None else brief_data()), view="brief")
        target = state_dir() / "session-brief.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
    except Exception:
        pass


def context_data(branch: str | None = None) -> dict:
    try:
        project = multi_worktree.snapshot(ROOT)
        result = read_model().context(branch)
        if project:
            result["project_monitor"] = project
        return result
    except ReadModelError as exc:
        raise WorkflowError(str(exc)) from exc


def markdown_context(data: dict) -> str:
    state = data.get("overview_state") or data.get("state") or {}
    active = data.get("active_task") or {}
    contract = data.get("contract") or {}
    verification = data.get("verification") or {}
    lines = ["# 动态维护上下文", "",
             f"- 应用版本：{contract.get('application_version', __version__)}",
             f"- Event Schema：v{contract.get('schema_version', SCHEMA_VERSION)}",
             f"- 当前分支：`{data['branch']}`",
             f"- core_read_order：{', '.join(contract.get('core_read_order') or STATIC_READ_ORDER)}",
             f"- 当前状态：{state.get('status', '未设置')}"]
    if active:
        lines += ["", "## 活动任务", "",
                  f"- 任务：{active.get('task_id')}",
                  f"- 目标：{active.get('scope') or '未设置'}",
                  f"- 验收：{'；'.join(active.get('acceptance') or []) or '未设置'}",
                  f"- 轨道：{active.get('track') or '未设置'}",
                  f"- 生命周期阶段：{active.get('lifecycle_phase') or 'active'}",
                  f"- 改动摘要：{', '.join(active.get('changed_paths') or []) or '无'}"]
    else:
        lines += ["", "## 活动任务", "", "- 任务：无"]
    if verification:
        lines += ["", "## 测试回执与门禁", "",
                  f"- 验证档位：{verification.get('profile') or 'auto'}",
                  f"- 当前指纹：{verification.get('fingerprint') or '无'}",
                  f"- 要求套件：{', '.join(verification.get('required_suites') or []) or '仅内置 check_repository'}",
                  f"- 状态：{verification.get('status') or 'not-applicable'}"]
    if data.get("required_actions"):
        lines += ["", "## 待执行动作", ""]
        for item in data["required_actions"]:
            lines.append(f"- {item}")
    lines += ["", "## 带来源的投影状态", ""]
    for field in ("goal", "current_step", "judgment", "breakpoint", "next_steps", "blocker"):
        value = state.get(field)
        source = (data.get("field_sources") or {}).get(field) or {}
        if not value and not source:
            continue
        rendered = "；".join(value) if isinstance(value, list) else (value or "未设置")
        lines.append(
            f"- {field}：{rendered}｜"
            f"{source.get('event_type') or '无来源'} / {source.get('event_id') or '-'} / "
            f"task={source.get('task_id') or '-'}"
        )
    lines += ["", "## 真实断点", "", git_state_summary(data.get("git_state") or {})]
    if data.get("active_attempts"):
        lines += ["", "## 当前探索", ""]
        for attempt in data["active_attempts"]:
            lines.append(
                f"- `{attempt['branch']}`｜当前：{attempt.get('current_step') or '未设置'}｜"
                f"下一步：{attempt.get('next_step') or '未设置'}"
            )
    if data.get("recent_handoffs"):
        lines += ["", "## 最近交接", ""]
        for item in data["recent_handoffs"][:3]:
            lines.append(f"- {item['occurred_at']}｜{item['task']}｜{item['result']}｜主目标：{item['main_goal_change']}")
    return "\n".join(lines) + "\n"


def query_output(kind: str, limit: int) -> list[dict]:
    try:
        result = read_model().records(kind, limit)
        if kind == "history":
            for item in result:
                item.pop("payload_json", None)
        return result
    except ReadModelError as exc:
        raise WorkflowError(str(exc)) from exc


def render_records(records: list[dict], fmt: str) -> str | list[dict]:
    if fmt == "json":
        return records
    lines: list[str] = []
    for record in records:
        lines.append("- " + " | ".join(f"{key}: {value}" for key, value in record.items()))
    return "\n".join(lines) + ("\n" if lines else "")


def catalog_write_context() -> tuple[dict, str]:
    record = read_active()
    return record, assert_active_branch(record)


def next_catalog_ingest_task_id() -> str:
    date = datetime.now(resolve_timezone(config()["timezone"])).strftime("%Y%m%d")
    prefix = f"{date}_catalog_ingest_"
    connection = database()
    try:
        used = connection.task_ids_like(prefix)
    finally:
        connection.close()
    for index in range(1, 1000):
        candidate = f"{prefix}{index:03d}"
        if candidate not in used:
            return candidate
    raise WorkflowError("当天的 catalog ingest 自动任务编号已用尽")


def catalog_auto_start(filename: str) -> dict:
    classification = classify_branch(current_branch())
    if classification["kind"] != "stable":
        raise WorkflowError("探索分支上没有活动任务；请先手工 start，再运行 catalog ingest")
    task_id = next_catalog_ingest_task_id()
    return start_task(argparse.Namespace(
        task_id=task_id,
        kind="analysis",
        scope=f"登记科研资料 {filename}",
        acceptance=[f"{filename} 已进入科研资料索引"],
        task_size="small",
        git_commit="never",
        track="stable",
        topic=None,
        verification_profile="auto",
    ))


def catalog_auto_finish(success: bool, note: str, evidence: list[str]) -> dict:
    record = read_active()
    return finish_task(argparse.Namespace(
        task_id=record["task_id"],
        result="completed" if success else "failed",
        note=note,
        evidence=evidence,
        commit_message=None,
        attempt_state=None,
        goal=None,
        current_step=None,
        judgment=None,
        breakpoint=note,
        blocker=None,
        status=None,
        next=None,
    ))


def catalog_runtime() -> CatalogRuntime:
    return CatalogRuntime(
        root=ROOT,
        database=database,
        emit=emit,
        persist=persist,
        write_context=catalog_write_context,
        timestamp=timestamp,
        has_active_task=lambda: active_row() is not None,
        auto_start=catalog_auto_start,
        auto_finish=catalog_auto_finish,
    )


def db_command(args: argparse.Namespace) -> dict:
    if args.db_command == "rebuild":
        if active_row() is not None:
            raise WorkflowError("活动任务期间不能手工重建数据库，以免丢失本地文件基线")
        for path in (database_path(), Path(str(database_path()) + "-wal"), Path(str(database_path()) + "-shm")):
            safe_unlink(path, ignore_errors=False)
        connection = repository(rebuild(database_path(), journal_path()))
        count = connection.event_count()
        connection.close()
        return {"status": "rebuilt", "events": count}
    connection = database()
    integrity = connection.integrity()
    event_count = connection.event_count()
    stored = connection.journal_hash()
    connection.close()
    current_hash = journal_hash(journal_path())
    output = {"status": "passed" if integrity == "ok" else integrity, "schema_version": SCHEMA_VERSION,
              "events": event_count, "journal_hash": current_hash,
              "database_matches_journal": bool(stored and stored == current_hash)}
    if args.db_command == "verify" and (integrity != "ok" or not output["database_matches_journal"]):
        raise WorkflowError("数据库完整性验证失败")
    return output


def diagnostic_check_snapshot() -> dict:
    """Collect check/db-verify evidence without creating or rebuilding the database."""
    errors: list[str] = []
    try:
        cfg = config()
        if cfg.get("version") != 3:
            errors.append("workflow_config_version")
        if cfg.get("core_read_order") != STATIC_READ_ORDER:
            errors.append("core_read_order")
        if cfg.get("maintenance_store") != DEFAULT_STORE:
            errors.append("maintenance_store")
    except Exception:
        errors.append("workflow_config_unreadable")
    for relative in (*STATIC_READ_ORDER, "maintenance/events.jsonl", resolve_installation_relative(ROOT).as_posix()):
        if not (ROOT / relative).is_file():
            errors.append(f"missing:{relative}")

    database_result: dict = {"status": "missing", "database_matches_journal": False}
    path = database_path()
    if path.is_file():
        try:
            actual_hash = journal_hash(journal_path())
            database_result = verification_snapshot(path, actual_hash)
        except Exception as exc:
            database_result = {"status": "failed", "error_type": type(exc).__name__}
    git_result = {"relation": "unknown", "branch_kind": "unknown"}
    try:
        state = read_model().git_state(branch_policy()["default_branch"])
        git_result = {
            "relation": state.get("relation") or "unknown",
            "branch_kind": classify_branch(state.get("branch") or "").get("kind") or "unknown",
        }
    except Exception:
        pass
    return {
        "check": {"status": "passed" if not errors else "failed", "errors": errors},
        "db_verify": database_result,
        "git": git_result,
    }


def diagnostics_command(args: argparse.Namespace) -> dict:
    if args.diagnostics_command == "status":
        return diagnostics_status(ROOT)
    if args.diagnostics_command == "resolve":
        return resolve_diagnostic(
            ROOT, args.fingerprint, reason=args.reason, application_version=__version__,
        )
    if args.diagnostics_command == "cleanup":
        return cleanup_resolved_diagnostics(ROOT)
    output = args.output or (
        ROOT / "diagnostics-export" /
        f"workflow-monitor-diagnostics-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    )
    result = export_diagnostics(
        ROOT,
        output,
        application_version=__version__,
        schema_version=SCHEMA_VERSION,
        execution_mode=execution_mode(),
        checks=diagnostic_check_snapshot,
    )
    try:
        relative = output.resolve().relative_to(ROOT).as_posix()
        ignored = run_git(["check-ignore", "--quiet", "--", relative], check=False).returncode == 0
        if not ignored:
            result["warning"] = "诊断包位于项目内且未被 Git 忽略；提交前请移出或加入忽略规则"
    except (OSError, ValueError):
        pass
    if args.open_issue:
        result["issue_opened"] = open_bug_report(
            incident_id=result.get("latest_incident_id"), version=__version__,
        )
    return result


def workflow_hook_installed() -> bool:
    configured = run_git(["config", "--local", "--get", "core.hooksPath"], check=False).stdout.strip()
    registry = registry_for(ROOT)
    if registry and registry.setting("unified"):
        expected = registry.path.parent / "hooks"
        return bool(configured) and (ROOT / configured).resolve() == expected.resolve() and (expected / "pre-commit").is_file()
    return configured == TRACKED_HOOKS_DIR


def dashboard_action_state() -> dict:
    """Return the small mutable-state projection used by Dashboard actions (strictly read-only)."""
    from ...infrastructure.persistence.database import open_readonly
    from ...infrastructure.persistence.store import schema_layout_is_current

    branch = current_branch()
    classification = classify_branch(branch)
    writer = read_writer_lock(state_dir())
    sidecar = None
    try:
        sidecar = load_active_state(state_dir())
    except ActiveTaskError as exc:
        sidecar = {"phase": "invalid", "error": str(exc)}
    active: dict | None = None
    active_record: dict | None = None
    changed_paths: list[str] = []
    worktree_snapshot: dict = {}
    try:
        record = read_active(include_suspended=True)
        active_record = record
        record_invocation_baseline(record.get("baseline"))
        worktree_snapshot = snapshot(record.get("baseline"))
        changed_paths = changed(record.get("baseline", {}), worktree_snapshot)
        phase = str(record.get("recovery_phase") or "active")
        checkpoint = record.get("checkpoint") or {}
        blocker = str(checkpoint.get("blocker") or "")
        remediation = (
            ["workflow-monitor task resume", "workflow-monitor end --compact"]
            if phase in {"paused", "blocked"}
            else []
        )
        active = {
            "task_id": record["task_id"],
            "started_at": record["started_at"],
            "branch": record.get("git", {}).get("branch"),
            "track": record.get("git", {}).get("track"),
            "kind": record.get("declaration", {}).get("kind"),
            "scope": record.get("declaration", {}).get("scope"),
            "status": phase,
            "recovery_phase": phase,
            "state_updated": bool(record.get("state_updated")),
            "base_head": record.get("git", {}).get("base_head"),
            "blocker": blocker,
            "checkpoint": checkpoint,
            "changed_paths": changed_paths,
            "remediation_commands": remediation,
        }
    except WorkflowError as exc:
        if "没有活动任务" not in str(exc):
            sidecar = sidecar or {"phase": "invalid", "error": str(exc)}
    dirty = git_dirty_paths()
    if not worktree_snapshot:
        head_result = run_git(["rev-parse", "--verify", "HEAD"], check=False)
        worktree_material = {
            "head": head_result.stdout.strip() if head_result.returncode == 0 else None,
            "dirty": dirty,
        }
    else:
        worktree_material = {
            path: worktree_snapshot.get(path)
            for path in changed_paths
        }
    model = MaintenanceReadModel(database_path(), journal_path(), lambda: branch)
    git_state = model.git_state(branch_policy()["default_branch"])
    current_jhash = journal_hash(journal_path())
    db_needs_rebuild = False
    db_reason: str | None = None
    last_completed: dict | None = None
    attempt: dict | None = None
    db_file = database_path()
    if not db_file.is_file():
        db_needs_rebuild = True
        db_reason = "missing"
    else:
        ro_conn = None
        try:
            ro_conn = open_readonly(db_file, timeout=2.0)
            repo = repository(ro_conn)
            version = repo.user_version()
            if version != SCHEMA_VERSION or not schema_layout_is_current(ro_conn):
                db_needs_rebuild = True
                db_reason = "outdated_schema"
            else:
                stored_hash = repo.journal_hash()
                if current_jhash and (stored_hash is None or stored_hash != current_jhash):
                    db_needs_rebuild = True
                    db_reason = "journal_mismatch"
                last_completed = repo.last_completed_task()
                if classification["kind"] == "exploration":
                    attempt = model._attempt(ro_conn, branch)
        except (OSError, DatabaseError):
            db_needs_rebuild = True
            db_reason = "unreadable"
        finally:
            if ro_conn is not None:
                ro_conn.close()
    installed = installed_project_version()
    if db_needs_rebuild:
        health_errors = ["投影数据库缺失或已过期；请运行 workflow-monitor db rebuild"]
    else:
        try:
            health_errors = check_repository()
        except Exception as exc:
            health_errors = [str(exc)]
    preflight = (
        task_finish_preflight(active_record, health_errors=health_errors, current_snapshot=worktree_snapshot)
        if active_record else None
    )
    return {
        "application_version": __version__,
        "build_identity": build_identity(),
        "project_version": installed,
        "installed": workflow_hook_installed(),
        "frozen": is_frozen(),
        "branch": branch,
        "classification": classification,
        "active_task": active,
        "sidecar": sidecar,
        "writer_lock": writer,
        "changed_paths": changed_paths,
        "dirty_paths": dirty,
        "worktree_signature": hashlib.sha256(canonical_json(worktree_material).encode("utf-8")).hexdigest(),
        "journal_hash": current_jhash,
        "git": git_state,
        "attempt": attempt,
        "health_errors": health_errors,
        "db_needs_rebuild": db_needs_rebuild,
        "db_reason": db_reason,
        "remediation_command": "workflow-monitor db rebuild" if db_needs_rebuild else None,
        "finish_preflight": preflight,
        "automatic_verification_suites": list((config().get("verification_commands") or {}).keys()),
        "checkpoint_status": (preflight or {}).get("checkpoint_status", "not-applicable"),
        "last_completed": last_completed,
    }


def dashboard_action_service() -> WorkflowActionService:
    return build_action_service(ROOT, state_provider=dashboard_action_state)
