"""Project maintenance command implementation backed by SQLite and JSONL events."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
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
    CatalogError,
    CatalogRuntime,
    catalog_command,
    configure_catalog_parser,
    decode_item,
    migrate_analysis,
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
from ...infrastructure.persistence.store import (
    SCHEMA_VERSION,
    StoreError,
    canonical_json,
    connect,
    ensure_database,
    journal_hash,
    load_events,
    new_event,
    rebuild,
    record_events,
    resolve_timezone,
    validate_event,
)
from ...infrastructure.persistence.database import (
    DatabaseError,
    ProjectDatabase,
    repository,
    verification_snapshot,
)
from ...infrastructure.system.project_manager import (
    HOOK_TEMPLATE,
    INSTALLATION_PATH,
    ProjectManagerError,
    apply_project_update,
    initialize_project,
    installation_record,
    write_json,
)
from ...infrastructure.system.resource_layout import catalog_consistency_errors, catalog_consistency_issues, ensure_resource_directories
from ...core.resource_gate import normalize_references
from ...infrastructure.config_paths import (
    PRIMARY_CONFIG_PATH,
    has_project_config,
    resolve_config_path,
    resolve_installation_path,
    resolve_installation_relative,
)
from ...infrastructure.system.updater import UpdateError, check_latest_update, run_update, version_report
from ...infrastructure.persistence.transaction import MutationLockError, mutation_lock, read_writer_lock
from ...infrastructure.system.runtime import is_frozen
from ...infrastructure.system.verification import (
    clear_test_receipts,
    load_test_receipts,
    receipt_summary,
    work_content_fingerprint,
)
from ...infrastructure.git.build_identity import build_identity
from ...application.action_service import ActionProgress, WorkflowActionService, action_spec
from ...composition import build_action_service
from ...core.branches import classify_branch as classify_branch_with_policy
from ...core.privacy import added_json_findings, added_line_categories, sanitize_public_payload
from ...infrastructure.persistence.project_registry import registry_for, RegistryError
from ...infrastructure.system import multi_worktree


PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_MARKER = PRIMARY_CONFIG_PATH
ROOT = Path.cwd().resolve()
MARKER = resolve_config_path(ROOT)
TASK_ID_RE = re.compile(r"^\d{8}_[a-z0-9][a-z0-9_-]*_\d{3}$")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
STAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MANAGED_HOOK_MARKER = "# project-maintenance-hooks managed"
TRACKED_HOOKS_DIR = ".githooks"
STATIC_READ_ORDER = [
    "maintenance/CORE.md",
]
DEFAULT_BRANCH_POLICY = {
    "default_branch": "main",
    "exploration_types": ["research", "experiment", "sandbox"],
    "archive_prefix": "archive",
    "success_integration": "squash_pr",
    "require_user_merge_confirmation": True,
}
DEFAULT_STORE = {
    "engine": "sqlite",
    "database": ".project_hooks/maintenance.sqlite3",
    "journal": "maintenance/events.jsonl",
    "schema_version": SCHEMA_VERSION,
}
STATE_ARGUMENTS = (
    "goal", "current_step", "judgment", "breakpoint", "blocker", "status", "main_goal_version",
)
DAILY_HELP = """\
usage: workflow-monitor [-h] [--help-all] [--project PATH] {context,start,report,end,diagnostics,privacy} ...

项目内维护入口。冻结 EXE 无参数启动桌面界面；AI 代理使用显式子命令。

日常命令:
  context     读取上下文；AI 使用 --view brief，门禁使用 --view verification
  start       开始任务生命周期
  report      按需填报进展、证据与审阅结果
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
  project, stage, state, history, explorations, catalog

程序目录:
  program migrate-analysis  预览或迁移旧 resources/analysis 内容

探索流程:
  attempt, exploration, prepare-pr, archive-attempt

数据维护:
  db, diagnostics, privacy

多工作树并行:
  worktree enable --check|--apply, worktree list/remove
  status/context --all, task pause/resume/heartbeat, events sync, conflict list/show/resolve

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
    development = PACKAGE_ROOT.parent
    return development if has_project_config(development) else None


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
    if args.command == "conflict":
        return args.conflict_command != "resolve"
    if args.command == "review" or (args.command == "end" and getattr(args, "check_only", False)):
        return True
    if args.command in {None, "version", "context", "check", "status", "branch-status",
                        "history", "explorations", "dashboard", "diagnostics", "agent-hook"}:
        return True
    if args.command == "update" and args.check:
        return True
    if args.command == "attempt" and args.attempt_command == "show":
        return True
    if args.command == "task" and args.task_command == "recover":
        return False
    if args.command == "project" and args.project_command == "show":
        return True
    if args.command == "stage" and args.stage_command in {"list", "show"}:
        return True
    if args.command == "db" and args.db_command in {"status", "verify"}:
        return True
    if args.command == "catalog" and (
        args.catalog_command in {"list", "show", "context"}
        or (args.catalog_command == "reconcile" and not args.apply)
        or (args.catalog_command == "folder" and args.folder_command in {"list", "index"})
        or (args.catalog_command == "migrate-layout" and args.dry_run)
    ):
        return True
    if args.command == "program" and args.program_command == "migrate-analysis" and not args.apply:
        return True
    return False


def command_requires_project_lock(args: argparse.Namespace) -> bool:
    """The update parent stages a verified EXE; its migration child owns writes."""
    if args.command == "start" and registry_for(ROOT) and (getattr(args, "track", None) in {"research", "experiment", "sandbox"}) and not os.environ.get(multi_worktree.RESERVATION_ENV):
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
    except (DatabaseError, StoreError) as exc:
        raise WorkflowError(str(exc)) from exc


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot() -> dict[str, dict]:
    ignored_dirs = {".git", ".project_hooks", ".worktrees", "__pycache__", ".pytest_cache", "node_modules", ".venv"}
    result: dict[str, dict] = {}
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [name for name in dirs if name not in ignored_dirs]
        for name in files:
            path = Path(base) / name
            rel = path.relative_to(ROOT).as_posix()
            stat = path.stat()
            item = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
            if stat.st_size <= 8 * 1024 * 1024:
                item["sha256"] = sha256(path)
            result[rel] = item
    return result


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
    if policy != DEFAULT_BRANCH_POLICY:
        raise WorkflowError("branch_policy 与项目维护协议不一致")
    return policy


def classify_branch(branch: str) -> dict:
    return classify_branch_with_policy(branch, branch_policy())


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


def check_repository(
    *, raise_on_error: bool = False, include_catalog_consistency: bool = True,
) -> list[str]:
    cfg = config()
    errors: list[str] = []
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
    errors.extend(markdown_link_errors(ignore_resources=not include_catalog_consistency))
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
            errors.extend(issue["message"] for issue in catalog_consistency_issues(ROOT, catalog_items, connection.catalog_folders()))
    except (WorkflowError, DatabaseError) as exc:
        errors.append(f"维护数据库检查失败: {exc}")
    finally:
        if connection is not None:
            connection.close()
    if errors and raise_on_error:
        raise WorkflowError("项目维护检查失败:\n- " + "\n- ".join(errors))
    return errors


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


def update_active_flags(*, state_updated: bool = False) -> None:
    record = read_active()
    next_state_updated = bool(record["state_updated"] or state_updated)
    registry = registry_for(ROOT) if is_git_repo() else None
    if registry:
        save_active(_base_active_record(record), state_updated=int(next_state_updated),
                    phase=record.get("recovery_phase", "active"), finish=record.get("finish"))
        return
    save_active_state(
        state_dir(), {key: value for key, value in record.items()
                     if key not in {"state_updated", "recovery_phase", "finish"}},
        state_updated=next_state_updated,
        phase=record.get("recovery_phase", "active"),
        finish=record.get("finish"),
    )
    connection = database()
    connection.update_active_flags(
        record["task_id"], state_updated=state_updated,
    )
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
        raise WorkflowError(f"项目资料和研究篇章只能在 {default} 的 stable 活动任务中更新")
    return record, branch


def decode_stage(row: dict) -> dict:
    item = dict(row)
    item["acceptance"] = json.loads(item.pop("acceptance_json"))
    item["evidence"] = json.loads(item.pop("evidence_json"))
    return item


def stage_history(stage_id: str) -> tuple[list[dict], dict | None]:
    revisions, pause = [], None
    for event in load_events(journal_path()):
        payload = event.get("payload") or {}
        if payload.get("stage_id") != stage_id:
            continue
        if event["event_type"] == "stage.revised":
            revisions.append({
                "event_id": event["event_id"], "occurred_at": event["occurred_at"],
                "task_id": event.get("task_id"), "revision": payload.get("revision", ""),
                "summary": payload.get("summary", ""), "evidence": payload.get("evidence") or [],
            })
        elif event["event_type"] == "stage.state_changed" and payload.get("status") == "paused":
            pause = {
                "kind": payload.get("pause_kind") or "legacy",
                "note": payload.get("pause_note") or "",
                "occurred_at": event["occurred_at"], "task_id": event.get("task_id"),
            }
    return revisions, pause


def enrich_stage_history(item: dict) -> dict:
    revisions, pause = stage_history(item["stage_id"])
    item["revisions"], item["pause"] = revisions, pause
    return item


def active_stage(connection: ProjectDatabase) -> dict | None:
    row = connection.active_stage()
    return decode_stage(row) if row else None


def project_command(args: argparse.Namespace) -> dict | str:
    connection = database()
    try:
        row = connection.project_profile(branch_policy()["default_branch"])
        current = row if row else {
            "branch": branch_policy()["default_branch"], "description": "", "big_goal": "",
            "main_goal_version": "v1", "updated_at": None, "task_id": None, "event_id": None,
        }
        if row and row.get("event_id"):
            profile_event = next(
                (event for event in reversed(load_events(journal_path()))
                 if event["event_id"] == row["event_id"]),
                None,
            )
            if profile_event and "main_goal_version" not in profile_event["payload"]:
                legacy = connection.project_state(branch_policy()["default_branch"], fallback_to_main=True)
                if legacy and legacy.get("main_goal_version"):
                    current["main_goal_version"] = legacy["main_goal_version"]
    finally:
        connection.close()
    if args.project_command == "show":
        if args.format == "json":
            return current
        return (
            "# 项目资料\n\n"
            f"- 项目描述：{current.get('description') or '未设置'}\n"
            f"- 大目标：{current.get('big_goal') or '未设置'}\n"
            f"- 主目标版本：{current.get('main_goal_version') or 'v1'}\n"
            f"- 更新时间：{current.get('updated_at') or '未设置'}\n"
        )
    record, branch = stable_write_context()
    description = clean_text(args.description, "项目描述", 500)
    big_goal = clean_text(args.big_goal, "大目标", 500)
    main_goal_version = clean_text(args.main_goal_version, "主目标版本", 100)
    if description is None and big_goal is None and main_goal_version is None:
        raise WorkflowError("project update 至少提供 --description、--big-goal 或 --main-goal-version")
    payload = {
        "description": description if description is not None else current.get("description", ""),
        "big_goal": big_goal if big_goal is not None else current.get("big_goal", ""),
        "main_goal_version": main_goal_version if main_goal_version is not None else current.get("main_goal_version", "v1"),
    }
    persist([emit("project.profile_updated", branch=branch, task_id=record["task_id"], payload=payload)])
    return payload


def stage_command(args: argparse.Namespace, pending_events: list | None = None) -> dict | list[dict] | str:
    if getattr(args, "all_branches", False) or getattr(args, "source", None):
        model = read_model()
        model.attempts_across_branches()
        versions = getattr(model, "_stage_variants", [])
        if getattr(args, "source", None):
            versions = [item for item in versions if args.source in item["sources"] and (not args.stage_id or item["stage_id"] == args.stage_id)]
            if not versions:
                raise WorkflowError("找不到该来源的篇章；请先运行 stage list --all-branches")
        if args.format == "json":
            return versions
        return "# 篇章分支版本\n" + "\n".join(
            f"- {item['stage_id']} | {item['version']} | {', '.join(item['sources'])} | {item.get('summary') or item.get('goal', '')}"
            for item in versions) + "\n"
    connection = database()
    try:
        if args.stage_command == "list":
            items = [enrich_stage_history(decode_stage(row)) for row in connection.stages(args.limit)]
            if args.format == "json":
                return items
            lines = ["# 研究篇章", ""]
            lines.extend(
                f"- {item['sequence']}. `{item['stage_id']}`｜{item['title']}｜{item['status']}｜"
                f"{item['current_step'] or '未记录当前步骤'}"
                for item in items
            )
            if not items:
                lines.append("没有研究篇章记录。")
            return "\n".join(lines) + "\n"
        if args.stage_command == "show":
            if args.stage_id:
                row = connection.stage(args.stage_id)
            else:
                row = connection.active_stage()
            if row is None:
                raise WorkflowError("找不到指定研究篇章" if args.stage_id else "当前没有 active 研究篇章")
            item = enrich_stage_history(decode_stage(row))
            if args.format == "json":
                return item
            acceptance = "\n".join(f"- {value}" for value in item["acceptance"]) or "- 未设置"
            evidence = "\n".join(f"- {value}" for value in item["evidence"]) or "- 无"
            revisions = "\n".join(
                f"- {value['occurred_at']}｜{value['revision']}｜新概况：{value['summary']}｜证据：{'；'.join(value['evidence'])}"
                for value in item["revisions"]
            ) or "- 无"
            pause = item.get("pause") or {}
            pause_text = (
                f"{pause.get('kind')}｜{pause.get('note') or '无说明'}｜{pause.get('occurred_at')}"
                if item["status"] == "paused" else "不适用"
            )
            return (
                f"# {item['title']}\n\n- ID：`{item['stage_id']}`\n- 状态：{item['status']}\n"
                f"- 目标：{item['goal']}\n- 当前步骤：{item['current_step'] or '未设置'}\n"
                f"- 下一步：{item['next_step'] or '未设置'}\n- 阻塞：{item['blocker'] or '无。'}\n\n"
                f"## 验收条件\n\n{acceptance}\n\n## 总结\n\n{item['summary'] or '未设置'}\n\n"
                f"## 证据\n\n{evidence}\n\n## 判断演化\n\n{revisions}\n\n## 暂停信息\n\n{pause_text}\n"
            )
    finally:
        connection.close()

    record = read_active()
    branch = assert_active_branch(record)
    if record["git"]["track"] != "stable" and (
        args.stage_command != "update" or args.stage_id != (record.get("stage") or {}).get("stage_id")
    ):
        raise WorkflowError("探索任务只能修订其关联篇章")
    connection = database()
    try:
        if args.stage_command == "start":
            if not STAGE_ID_RE.fullmatch(args.stage_id):
                raise WorkflowError("stage_id 只能使用小写字母、数字和连字符")
            if connection.stage(args.stage_id) is not None:
                raise WorkflowError(f"研究篇章已存在: {args.stage_id}")
            existing = active_stage(connection)
            if existing:
                raise WorkflowError(f"已有 active 研究篇章: {existing['stage_id']}")
            title = clean_text(args.title, "篇章标题", 100)
            goal = clean_text(args.goal, "篇章目标", 500)
            acceptance = [clean_text(item, "验收条件", 1000) for item in args.acceptance]
            sequence = connection.next_stage_sequence()
            payload = {"stage_id": args.stage_id, "sequence": sequence, "title": title,
                       "goal": goal, "acceptance": acceptance}
            persist([emit("stage.started", branch=branch, task_id=record["task_id"], payload=payload)])
            return payload | {"status": "active"}

        row = connection.stage(args.stage_id)
        if row is None:
            raise WorkflowError(f"找不到研究篇章: {args.stage_id}")
        stage = decode_stage(row)
        if stage["status"] in {"completed", "cancelled"}:
            raise WorkflowError(f"{stage['status']} 研究篇章不能再更新")
        fields = {
            "summary": clean_text(args.summary, "篇章概况", 2000),
            "current_step": clean_text(args.current_step, "当前步骤", 500),
            "next_step": clean_text(args.next_step, "下一步", 500),
            "blocker": clean_text(args.blocker, "篇章阻塞", 500),
        }
        evidence = [clean_text(item, "篇章证据", 1000) for item in (args.evidence or [])]
        revision = clean_text(args.revision, "判断修订说明", 1000)
        pause_kind = args.pause_kind
        pause_note = clean_text(args.pause_note, "暂停或暂时收束说明", 1000)
        requested = {key: value for key, value in fields.items() if value is not None}
        if evidence:
            requested["evidence"] = evidence
        status = args.status
        if status is None and not requested and revision is None:
            raise WorkflowError("stage update 至少提供一个更新字段或 --status")
        if revision is not None and ("summary" not in requested or not evidence):
            raise WorkflowError("--revision 必须同时提供 --summary 和至少一项 --evidence")
        if revision is None and (pause_kind is not None or pause_note is not None):
            if status != "paused":
                raise WorkflowError("--pause-kind 和 --pause-note 只能与 --status paused 一起使用")
        if status == "paused" and (pause_kind is None or pause_note is None):
            raise WorkflowError("研究篇章进入 paused 时必须提供 --pause-kind 和 --pause-note")
        if status != "paused" and (pause_kind is not None or pause_note is not None):
            raise WorkflowError("--pause-kind 和 --pause-note 只能与 --status paused 一起使用")
        if status == "active" and stage["status"] != "paused":
            raise WorkflowError("只有 paused 研究篇章可以恢复为 active")
        if status == "active":
            other = active_stage(connection)
            if other and other["stage_id"] != stage["stage_id"]:
                raise WorkflowError(f"已有 active 研究篇章: {other['stage_id']}")
        final_summary = requested.get("summary", stage["summary"])
        final_evidence = [*stage["evidence"], *evidence]
        if status == "completed":
            projected = read_model().attempts_across_branches()
            local_attempts = connection.attempt_states()
            by_branch = {item["branch"]: item for item in [*projected, *local_attempts]}
            active_branches = sorted(
                item["branch"] for item in by_branch.values()
                if item.get("stage_id") == stage["stage_id"] and item.get("state") == "active"
            )
            if active_branches:
                raise WorkflowError("研究篇章仍有 active 探索: " + ", ".join(active_branches))
            if not final_summary or not final_evidence:
                raise WorkflowError("completed 研究篇章必须填写篇章回顾并至少记录一项证据")
        if status == "paused" and pause_kind == "temporary-closure":
            projected = read_model().attempts_across_branches()
            local_attempts = connection.attempt_states()
            by_branch = {item["branch"]: item for item in [*projected, *local_attempts]}
            active_branches = sorted(
                item["branch"] for item in by_branch.values()
                if item.get("stage_id") == stage["stage_id"] and item.get("state") == "active"
            )
            if active_branches:
                raise WorkflowError("研究篇章暂时收束前必须处理 active 探索: " + ", ".join(active_branches))
        events = []
        if requested:
            event_type = "stage.revised" if revision is not None else "stage.updated"
            payload = {"stage_id": stage["stage_id"], **requested}
            if revision is not None:
                payload["revision"] = revision
            events.append(emit(event_type, branch=branch, task_id=record["task_id"], payload=payload))
        if status is not None and status != stage["status"]:
            events.append(emit("stage.state_changed", branch=branch, task_id=record["task_id"],
                               payload={"stage_id": stage["stage_id"], "status": status,
                                        **({"pause_kind": pause_kind, "pause_note": pause_note}
                                           if status == "paused" else {})}))
        if not events:
            raise WorkflowError("研究篇章内容和状态均未变化")
        (pending_events.extend(events) if pending_events is not None else persist(events))
        return {"stage_id": stage["stage_id"], **requested,
                **({"revision": revision} if revision is not None else {}),
                **({"pause_kind": pause_kind, "pause_note": pause_note} if status == "paused" else {}),
                "status": status or stage["status"]}
    finally:
        connection.close()


def start_task(args: argparse.Namespace) -> dict:
    registry = registry_for(ROOT)
    reserved = registry.task(args.task_id) if registry else None
    if registry and reserved is None:
        # Internal stable operations (for example catalog ingest) use the same
        # authority as explicit starts. Public explicit IDs are rejected earlier.
        if current_branch() != "main" or args.track not in {None, "stable"}:
            raise WorkflowError("探索任务应从主工作树通过 start 自动建树")
        day = datetime.now(resolve_timezone(config()["timezone"])).strftime("%Y%m%d")
        reserved = registry.reserve(ROOT, day, track="stable")
        args.task_id = reserved["task_id"]
        registry.bind(ROOT, args.task_id, reserved["token"])
    if active_row() is not None and not (reserved and reserved["status"] == "starting" and not json.loads(reserved["state_json"]).get("record")):
        raise WorkflowError("已有活动任务，请先执行 status/end")
    if not TASK_ID_RE.fullmatch(args.task_id) and not (registry and re.fullmatch(r"\d{8}-\d{3,}", args.task_id)):
        raise WorkflowError("task_id 必须为 YYYYMMDD_<slug>_NNN")
    original_branch = current_branch()
    classification = classify_branch(original_branch)
    requested_track, requested_topic = args.track, args.topic
    connection = database()
    try:
        linked_stage = active_stage(connection)
    finally:
        connection.close()
    planned_exploration = (
        requested_track in {"research", "experiment", "sandbox"}
        or classification["kind"] == "exploration"
    )
    stage_choice = getattr(args, "stage", "auto")
    new_stage = getattr(args, "new_stage", None)
    previous_stage = getattr(args, "previous_stage", None)
    stage_events_payloads = []
    if stage_choice == "none" or (stage_choice == "auto" and not planned_exploration):
        linked_stage = None
    elif stage_choice == "new":
        if not planned_exploration:
            raise WorkflowError("组合创建篇章用于探索任务；维护篇章请显式使用 stage start")
        if not isinstance(new_stage, dict) or set(new_stage) - {"stage_id", "title", "goal", "acceptance"}:
            raise WorkflowError("new_stage 必须提供 title、goal、acceptance，可选 stage_id")
        stage_id = new_stage.get("stage_id") or requested_topic
        if not stage_id or not STAGE_ID_RE.fullmatch(stage_id):
            raise WorkflowError("新篇章 ID 只能使用小写字母、数字和连字符")
        if not all(new_stage.get(name) for name in ("title", "goal", "acceptance")) or not isinstance(new_stage["acceptance"], list):
            raise WorkflowError("新篇章必须填写标题、目标和验收列表")
        connection = database()
        try:
            if connection.stage(stage_id):
                raise WorkflowError("篇章 ID 已存在，请选择现有篇章")
            sequence = connection.next_stage_sequence()
        finally:
            connection.close()
        if linked_stage:
            if (not isinstance(previous_stage, dict) or previous_stage.get("status") != "paused"
                    or not previous_stage.get("reason")):
                raise WorkflowError("已有活动篇章；请提供 previous_stage={status: paused, reason: 原因} 或选择当前篇章")
            stage_events_payloads.append(("stage.state_changed", {
                "stage_id": linked_stage["stage_id"], "status": "paused", "pause_kind": "interruption",
                "pause_note": clean_text(previous_stage["reason"], "暂停原因", 1000)}))
        payload = {"stage_id": stage_id, "sequence": sequence,
                   "title": clean_text(new_stage["title"], "篇章标题", 100),
                   "goal": clean_text(new_stage["goal"], "篇章目标", 500),
                   "acceptance": [clean_text(value, "篇章验收", 1000) for value in new_stage["acceptance"]]}
        stage_events_payloads.append(("stage.started", payload))
        linked_stage = payload
    elif stage_choice != "auto":
        connection = database()
        try:
            selected = connection.stage(stage_choice)
            if selected is None or selected["status"] != "active":
                raise WorkflowError("指定篇章不存在或未激活；请选择本分支活动篇章")
            linked_stage = decode_stage(selected)
        finally:
            connection.close()
    if stage_choice != "new" and (new_stage is not None or previous_stage is not None):
        raise WorkflowError("new_stage/previous_stage 只能与 --stage new 使用")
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
        depends_on = normalize_references(getattr(args, "depends_on", None))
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
        "declaration": {"kind": kind, "scope": args.scope, "out_of_scope": args.out_of_scope,
                        "acceptance": acceptance, "task_size": args.task_size, "git_commit": args.git_commit,
                        "verification_profile": args.verification_profile,
                        "depends_on": depends_on, "deliverable": deliverable},
        "resource_baseline": resource_baseline,
        "baseline": snapshot(),
        "git": {"is_repo": True, "dirty_paths": git_dirty_paths(), "head": base_head,
                "branch": branch, "base_branch": branch_policy()["default_branch"], "base_head": base_head,
                "track": classification["track"], "topic": classification["topic"]},
        "stage": {
            "stage_id": linked_stage["stage_id"] if linked_stage else None,
            "baseline_updated_at": linked_stage.get("updated_at") if linked_stage else None,
        },
    }
    events = [emit("task.started", branch=branch, task_id=args.task_id,
                   payload={**record["declaration"], "resource_baseline": resource_baseline})]
    events.extend(emit(kind, branch=branch, task_id=args.task_id, payload=payload)
                  for kind, payload in stage_events_payloads)
    if classification["kind"] == "exploration" and (created_branch or initialize_attempt):
        events.append(emit("attempt.started", branch=branch, task_id=args.task_id, payload={
            "attempt_id": reserved["workflow_id"] if reserved else args.task_id,
            "track": classification["track"], "topic": classification["topic"],
            "base_commit": base_head, "source_task_id": args.task_id,
            "stage_id": linked_stage["stage_id"] if linked_stage else None,
            "without_stage_reason": args.without_stage_reason,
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
    return {"task_id": args.task_id, "started_at": record["started_at"], "branch": branch, "track": classification["track"]}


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
        "changed_paths": changed(record["baseline"], snapshot()),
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
            "stage_review": {"stage_id": record.get("stage", {}).get("stage_id"), "result": "abandoned"},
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


def checkpoint_payload(record: dict, args: argparse.Namespace) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    if args.main_goal_version is not None:
        raise WorkflowError("--main-goal-version 不再属于 state；请使用 project update --main-goal-version")
    if args.goal is not None:
        if args.goal != record["declaration"]["scope"]:
            raise WorkflowError("--goal 与当前任务 scope 不同；请新建任务，或使用 stage update / project update")
        warnings.append("--goal 与 task.started.scope 相同，已忽略；目标只记录一次")
    if args.current_step and args.status and args.current_step != args.status:
        raise WorkflowError("--status 是 --current-step 的弃用别名，两者值不能冲突")
    current_step = args.current_step or args.status
    if args.status is not None:
        warnings.append("--status 已弃用，已映射到 --current-step")
    next_steps = args.next or []
    if len(next_steps) > 3:
        raise WorkflowError("state update 最多允许三个 --next")
    values = {
        "current_step": current_step,
        "judgment": args.judgment,
        "breakpoint": args.breakpoint,
        "next_actions": next_steps if args.next is not None else None,
        "blocker": args.blocker,
    }
    payload = {key: value for key, value in values.items() if value is not None}
    if payload:
        payload["workspace_fingerprint"] = work_content_fingerprint(ROOT)
        payload["changed_paths"] = [
            path for path in git_dirty_paths() if path != "maintenance/events.jsonl"
        ]
    return payload, warnings


def task_finish_preflight(
    record: dict,
    *,
    health_errors: list[str] | None = None,
    stage_review_result: str | None = None,
    checkpoint_override: str | None = None,
    current_snapshot: dict | None = None,
    result: str = "completed",
) -> dict:
    branch = record["git"]["branch"]
    task_id = record["task_id"]
    task_events = [event for event in load_events(journal_path()) if event.get("task_id") == task_id]
    linked_stage_id = (record.get("stage") or {}).get("stage_id")
    if not linked_stage_id and record.get("git", {}).get("track") != "stable":
        attempt = get_attempt(branch)
        linked_stage_id = attempt.get("stage_id") if attempt else None
    current = current_snapshot or snapshot()
    paths = changed(record["baseline"], current)
    return assemble_finish_preflight(
        ROOT,
        record,
        task_events,
        linked_stage_id=linked_stage_id,
        changed_paths=paths,
        health_errors=check_repository(include_catalog_consistency=False) if health_errors is None else health_errors,
        stage_review_result=stage_review_result,
        checkpoint_override=checkpoint_override,
        result=result,
    )


def state_arguments_requested(args: argparse.Namespace) -> bool:
    return any(getattr(args, name, None) is not None for name in STATE_ARGUMENTS) or args.next is not None


def state_update(args: argparse.Namespace) -> dict:
    record = read_active()
    branch = assert_active_branch(record)
    payload, warnings = checkpoint_payload(record, args)
    if not payload:
        if warnings:
            return {"checkpoint": None, "warnings": warnings}
        raise WorkflowError("state update 至少提供一个 checkpoint 字段")
    persist([emit("task.checkpointed", branch=branch, task_id=record["task_id"], payload=payload)])
    update_active_flags(state_updated=True)
    return {**payload, **({"warnings": warnings} if warnings else {})}


def attempt_update(args: argparse.Namespace) -> dict:
    record = read_active()
    branch = assert_active_branch(record)
    attempt = get_attempt(branch)
    if not attempt:
        raise WorkflowError("当前活动任务不属于探索尝试")
    if (args.hypothesis is None and args.conclusion is None and not args.evidence
            and args.current_step is None and args.progress is None and args.next_step is None):
        raise WorkflowError("attempt update 至少提供一个更新字段")
    payload = {
        "attempt_id": attempt["attempt_id"],
        "hypothesis": clean_text(args.hypothesis, "探索假设", 2000),
        "conclusion": clean_text(args.conclusion, "探索结论", 2000),
        "evidence": [clean_text(item, "探索证据", 1000) for item in (args.evidence or [])],
        "current_step": clean_text(args.current_step, "探索当前步骤", 500),
        "progress": clean_text(args.progress, "探索进展", 2000),
        "next_step": clean_text(args.next_step, "探索下一步", 500),
    }
    persist([emit("attempt.updated", branch=branch, task_id=record["task_id"], payload=payload)])
    return get_attempt(branch) or {}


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
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    run_git(["add", "--", relative_journal])
    return {"sanitized": True, "base_ref": ref, "event_count": len(sanitized_ids),
            "event_ids": sorted(sanitized_ids), "audit_event_added": True,
            "staged_path": relative_journal,
            "next": "审阅脱敏差异并运行 pre-commit 隐私检查；仅用 squash 集成，避免带入旧分支提交对象。"}


def pre_commit_check(finish_record: dict | None = None) -> None:
    if finish_record is None:
        check_repository(raise_on_error=True)
    else:
        durable = read_active()
        finish = durable.get("finish") or {}
        if (durable.get("recovery_phase") != "finishing" or durable["task_id"] != finish_record["task_id"]
                or finish.get("workspace_fingerprint") != work_content_fingerprint(ROOT)):
            raise WorkflowError("自动提交的任务收尾凭据缺失或工作内容已变化；请检查后恢复")
        assert_active_branch(durable)
        gate = task_finish_preflight(durable, result=finish["values"]["result"])
        if gate["blockers"]:
            raise WorkflowError("自动提交门禁失败：" + "；".join(i["message"] for i in gate["blockers"]))
    check_staged_privacy()
    if active_row() is not None:
        record = read_active()
        assert_active_branch(record)
        if not record["state_updated"]:
            raise WorkflowError("活动任务尚未记录 task checkpoint")


def install_git_hook(force: bool = False) -> str:
    ensure_resource_directories(ROOT)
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


def auto_commit(record: dict, paths: list[str], result: str, message: str | None) -> dict:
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
        pre_commit_check(record if (durable.get("finish") or {}).get("workspace_fingerprint") else None)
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
            "task_id", "result", "methods_action", "main_goal", "note",
            "evidence", "commit_message", "attempt_state", *STATE_ARGUMENTS, "next",
            "stage_review", "hypothesis", "progress", "conclusion", "clear", "stage_update", "reviews", "depends_on", "deliverable",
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


def stage_review(record: dict, requested: str | None) -> dict:
    stage_id = (record.get("stage") or {}).get("stage_id")
    if not stage_id and record.get("git", {}).get("track") != "stable":
        attempt = get_attempt(record["git"]["branch"])
        stage_id = attempt.get("stage_id") if attempt else None
    if not stage_id:
        return {"stage_id": None, "result": "not-applicable"}
    stage_events = [
        event for event in load_events(journal_path())
        if event.get("task_id") == record["task_id"]
        and event["event_type"] in {"stage.started", "stage.updated", "stage.revised", "stage.state_changed"}
        and event.get("payload", {}).get("stage_id") == stage_id
    ]
    if requested is None and stage_events:
        requested = "updated"
    if requested is None:
        completed = [e for e in load_events(journal_path()) if e["event_type"] == "review.recorded"
                     and e.get("task_id") == record["task_id"] and e["branch"] == record["git"]["branch"]
                     and e["payload"].get("object") == "stage:" + stage_id]
        if completed and completed[-1]["payload"].get("result") in {"updated", "reviewed-no-change"}:
            requested = completed[-1]["payload"]["result"]
    if requested is None:
        requested = "reviewed-no-change"
    if requested == "updated" and not stage_events:
        raise WorkflowError("--stage-review updated 无效：找不到本任务产生的研究篇章事件")
    if requested == "reviewed-no-change" and stage_events:
        raise WorkflowError("本任务已经更新研究篇章，--stage-review 必须选择 updated")
    return {"stage_id": stage_id, "result": requested}


def finish_task(args: argparse.Namespace) -> dict:
    record = read_active()
    if args.task_id is None:
        args.task_id = record["task_id"]
    if args.task_id != record["task_id"]:
        raise WorkflowError(f"活动任务是 {record['task_id']}，不是 {args.task_id}")
    branch = assert_active_branch(record)
    if getattr(args, "check_only", False):
        result = task_finish_preflight(record, stage_review_result=args.stage_review,
                                       result=getattr(args, "result", None) or "completed")
        result["review_summary"] = context_data().get("review_summary")
        return result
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
        paths = changed(record["baseline"], snapshot())
        report = {
            "task_id": args.task_id,
            "started_at": record["started_at"],
            "finished_at": pending_finish["finished_at"],
            **finish_values,
            "changed_paths": paths,
        }
        report["git"] = auto_commit(record, paths, finish_values["result"], args.commit_message)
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
    stage_error = None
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
    try:
        checked_review = stage_review(record, args.stage_review)["result"]
    except WorkflowError as exc:
        stage_error = str(exc)
        checked_review = args.stage_review
    inspection = task_finish_preflight(record, stage_review_result=checked_review, result=args.result)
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
    if args.main_goal is not None and args.main_goal != inspection["inferred"]["main_goal"]:
        non_test.append({"message": "--main-goal 与项目事件推导值冲突"})
    if stage_error:
        non_test.append({"message": stage_error})
    if non_test:
        raise WorkflowError("；".join(item["message"] + ("；" + item["next_action"] if item.get("next_action") else "") for item in non_test))
    try:
        if args.result != "blocked":
            run_missing(ROOT, record["task_id"], config(), inspection["verification"])
    except RuntimeError as exc:
        raise WorkflowError(str(exc)) from exc
    check_repository(raise_on_error=True, include_catalog_consistency=False)
    final_state_requested = False
    attempt = get_attempt(branch) if record["git"]["track"] != "stable" else None
    events: list[dict] = []
    if final_state_requested:
        checkpoint, _warnings = checkpoint_payload(record, args)
        if checkpoint:
            events.append(emit("task.checkpointed", branch=branch, task_id=args.task_id, payload=checkpoint))
    review = stage_review(record, args.stage_review)
    preflight = task_finish_preflight(
        record,
        stage_review_result=review["result"],
        checkpoint_override="fresh" if final_state_requested and checkpoint else None,
        result=args.result,
    )
    if preflight["blockers"]:
        details = "；".join(
            f"[{item['code']}] {item['message']}"
            + (f"；请运行：{item['next_action']}" if item.get("next_action") else "")
            for item in preflight["blockers"]
        )
        raise WorkflowError(details)
    inferred = preflight["inferred"]
    if args.main_goal is not None and args.main_goal != inferred["main_goal"]:
        raise WorkflowError(
            f"--main-goal {args.main_goal} 与 project.profile_updated 推导值 {inferred['main_goal']} 冲突"
        )
    compatibility_warnings = []
    if args.methods_action is not None:
        compatibility_warnings.append("--methods-action 已弃用且不再写入 v4 task.finished")
    if args.main_goal is not None:
        compatibility_warnings.append("--main-goal 已弃用；主目标变化由 project.profile_updated 推导")
    paths = changed(record["baseline"], snapshot())
    verification = preflight["verification"]
    if attempt:
        if effective_attempt_state:
            archive = f"archive/{branch}" if effective_attempt_state in {"negative", "inconclusive", "paused"} else None
            events.append(emit("attempt.state_changed", branch=branch, task_id=args.task_id, payload={
                "attempt_id": attempt["attempt_id"], "state": effective_attempt_state, "archive_branch": archive,
            }))
            if effective_attempt_state == "validated":
                events.append(emit("exploration.recorded", branch=branch, task_id=args.task_id, payload={
                    "exploration_id": branch, "attempt_id": attempt["attempt_id"],
                    "branch": branch, "result": "validated", "disposition_ref": "pending PR",
                }))
        elif args.result != "blocked":
            raise WorkflowError("探索任务结束时必须显式使用 --attempt-state")
    elif effective_attempt_state:
        raise WorkflowError("stable 任务不能使用 --attempt-state")
    evidence = "; ".join(args.evidence or [])
    events.append(emit("task.finished", branch=branch, task_id=args.task_id, payload={
        "evidence": evidence, "result": args.result,
        "note": args.note,
        "verification": verification["accepted"], "stage_review": review,
        "pending_resources": preflight["pending_resources"],
        "verification_problems": verification["problems"],
        "resource_blockers": preflight["facts"]["resource_blockers"] if args.result == "blocked" else [],
        "blocker": getattr(args, "blocker", None), "recovery_conditions": args.next or [],
    }))
    _fixed_finish_event_ids(args.task_id, events)
    acknowledgement = None
    explicit_stage_review = bool(
        getattr(args, "stage_review", None)
        or getattr(args, "reviews", None)
        or review.get("result") == "updated"
    )
    if review.get("stage_id") and explicit_stage_review:
        from ...core.reviews import digest
        key = "stage:" + review["stage_id"]
        explicit = [e for e in load_events(journal_path()) if e["event_type"] == "review.recorded"
                    and e.get("task_id") == record["task_id"] and e["payload"].get("object") == key
                    and e["payload"].get("result") in {"updated", "reviewed-no-change"}]
        if not explicit or getattr(args, "stage_review", None):
            item = next((i for i in context_data().get("reviews", []) if i["object"] == key), None)
            if item:
                sources = dict(item["sources"])
                acknowledgement = emit("review.recorded", branch=branch, task_id=args.task_id,
                    payload={"object": key, "branch": branch, "sources": sources, "result": review["result"]})
                events.insert(len(events) - 1, acknowledgement)
                _fixed_finish_event_ids(args.task_id, events)
                for event in events:
                    if event["event_type"] in {"attempt.state_changed", "task.finished"}:
                        sources["event:" + event["event_id"]] = digest(event["payload"])
    if explicit_stage_review:
        from .review_commands import coverage_completion
        completed = coverage_completion(runtime, record, events)
        if completed:
            old_finish_id = events[-1]["event_id"]
            events.insert(len(events) - 1, completed)
            _fixed_finish_event_ids(args.task_id, events)
            if acknowledgement is not None:
                sources = acknowledgement["payload"]["sources"]
                sources.pop("event:" + old_finish_id, None)
                sources["event:" + events[-1]["event_id"]] = digest(events[-1]["payload"])
    finished_at = timestamp()
    finish_values = {
        "result": args.result,
        "main_goal": inferred["main_goal"],
        "note": args.note,
        "attempt_state": effective_attempt_state,
        "verification": verification["accepted"], "stage_review": review,
        "pending_resources": preflight["pending_resources"],
        "verification_problems": verification["problems"],
        "resource_blockers": preflight["facts"]["resource_blockers"] if args.result == "blocked" else [],
        "blocker": getattr(args, "blocker", None), "recovery_conditions": args.next or [],
    }
    if compatibility_warnings:
        finish_values["deprecation_warnings"] = compatibility_warnings
    finish_state = {
        "signature": signature,
        "events": events,
        "values": finish_values,
        "finished_at": finished_at,
        "workspace_fingerprint": work_content_fingerprint(ROOT),
    }
    save_active(
        _base_active_record(record),
        state_updated=int(record["state_updated"] or final_state_requested),
        phase="finishing",
        finish=finish_state,
    )
    persist(events)
    if final_state_requested:
        record["state_updated"] = True
    paths = changed(record["baseline"], snapshot())
    report = {"task_id": args.task_id, "started_at": record["started_at"], "finished_at": finished_at,
              **finish_values,
              "changed_paths": paths}
    report["git"] = auto_commit(record, paths, args.result, args.commit_message)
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
    multi_worktree.assert_integratable(ROOT, current_branch())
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


def archive_attempt() -> dict:
    assert_no_active_task()
    branch = current_branch()
    registry = registry_for(ROOT)
    if registry and registry.setting("unified"):
        workflow = next((item for item in registry.workflows() if item["branch"] == branch), None)
        if workflow:
            from ...infrastructure.system.workflow_views import close_workflow
            return close_workflow(ROOT, workflow["workflow_id"], confirmed=True)
    attempt = get_attempt(branch)
    if classify_branch(branch)["kind"] != "exploration" or not attempt:
        raise WorkflowError("archive-attempt 只能在有效探索分支运行")
    if attempt["state"] == "validated":
        raise WorkflowError(
            "validated 探索不能使用 archive-attempt；成功合入 main 后请运行 "
            f"exploration archive-validated {branch}"
        )
    if attempt["state"] not in {"negative", "inconclusive", "paused"}:
        raise WorkflowError("尝试必须先通过 end 记录 negative、inconclusive 或 paused")
    if not has_finished_receipt(branch, attempt["state"]):
        raise WorkflowError("尝试必须先通过 end 记录对应的结束回执")
    check_repository(raise_on_error=True)
    assert_clean_worktree()
    target = f"archive/{attempt['track']}/{attempt['topic']}"
    if ref_exists(f"refs/heads/{target}") or ref_exists(f"refs/remotes/origin/{target}"):
        raise WorkflowError(f"归档分支已存在或与远程冲突: {target}")
    persist([emit("attempt.archived", branch=branch, task_id=None, payload={"attempt_id": attempt["attempt_id"], "archive_branch": target})])
    run_git(["branch", "-m", target])
    return {"archived": True, "from": branch, "branch": target, "network_actions_performed": False,
            "next": [f"提交 maintenance/events.jsonl 后执行 git push -u origin {target}",
                     f"回到 main 的稳定任务运行 project_hooks exploration import {target}"]}


def archive_validated_exploration(branch_ref: str) -> dict:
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
            from ...infrastructure.system.workflow_views import close_workflow
            return close_workflow(ROOT, workflow["workflow_id"], confirmed=True)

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
        if (event["event_type"] != "exploration.recorded"
                or event.get("branch") != source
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

    matching = [event for event in load_events(journal_path())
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


def context_data(branch: str | None = None) -> dict:
    try:
        project = multi_worktree.snapshot(ROOT)
        result = read_model().context(branch)
        if project:
            from ...core.stage_versions import annotate_parallel_conflicts
            annotate_parallel_conflicts(result, project)
            result["project_monitor"] = project
        return result
    except ReadModelError as exc:
        raise WorkflowError(str(exc)) from exc


def markdown_context(data: dict) -> str:
    state = data.get("overview_state") or data.get("state") or {}
    profile = data.get("project_profile") or {}
    stage = data.get("current_stage") or data.get("latest_stage") or {}
    active = data.get("active_task") or {}
    contract = data.get("contract") or {}
    verification = data.get("verification") or {}
    lines = ["# 动态维护上下文", "",
             f"- 应用版本：{contract.get('application_version', __version__)}",
             f"- Event Schema：v{contract.get('schema_version', SCHEMA_VERSION)}",
             f"- 当前分支：`{data['branch']}`",
             f"- core_read_order：{', '.join(contract.get('core_read_order') or STATIC_READ_ORDER)}",
             f"- 当前状态：{state.get('status', '未设置')}", f"- 主目标版本：{state.get('main_goal_version', '未设置')}",
             "", "## 活动任务", "",
             f"- 任务：{active.get('task_id') or '无'}",
             f"- 目标：{active.get('scope') or '未设置'}",
             f"- 验收：{'；'.join(active.get('acceptance') or []) or '未设置'}",
             f"- 轨道：{active.get('track') or '未设置'}",
             f"- 生命周期阶段：{active.get('lifecycle_phase') or 'idle'}",
             f"- 改动摘要：{', '.join(active.get('changed_paths') or []) or '无'}",
             "", "## 测试回执与门禁", "",
             f"- 验证档位：{verification.get('profile') or '无活动任务'}",
             f"- 当前指纹：{verification.get('fingerprint') or '无'}",
             f"- 要求套件：{', '.join(verification.get('required_suites') or []) or '仅内置 check_repository'}",
             f"- 状态：{verification.get('status') or 'not-applicable'}",
             "", "## 项目资料", "", f"- 项目描述：{profile.get('description') or '未设置'}",
             f"- 大目标：{profile.get('big_goal') or '未设置'}",
             "", "## 当前或最近研究篇章", "", f"- 篇章：{stage.get('title') or '未设置'}",
             f"- 篇章目标：{stage.get('goal') or '未设置'}",
             f"- 篇章概况：{stage.get('summary') or '未设置'}",
             f"- 当前步骤：{stage.get('current_step') or '未设置'}",
             f"- 下一步：{stage.get('next_step') or '未设置'}",
             f"- 篇章阻塞：{stage.get('blocker') or '无。'}"]
    if stage.get("status") == "paused":
        pause = stage.get("pause") or {"kind": "legacy", "note": ""}
        labels = {"interruption": "暂时中断", "temporary-closure": "暂时收束", "legacy": "历史暂停"}
        lines += [f"- 暂停类型：{labels.get(pause.get('kind'), pause.get('kind'))}",
                  f"- 暂停说明：{pause.get('note') or '旧日志未记录'}",
                  f"- 暂停时间：{pause.get('occurred_at') or '未知'}"]
    lines += ["", "### 判断演化", ""]
    lines.extend(
        f"- {item['occurred_at']}｜{item['revision']}｜新概况：{item['summary']}｜证据：{'；'.join(item['evidence'])}"
        for item in stage.get("revisions") or []
    )
    if not stage.get("revisions"):
        lines.append("- 尚无显式判断修订。")
    lines += ["", "## 研究注意事项", ""]
    for item in data.get("research_attention") or []:
        summary = (item.get("summary") or {}).get("zh-CN") or item.get("code")
        sources = "、".join(item.get("source_ids") or []) or "无"
        lines.append(f"- [{item.get('code')}] {summary}｜来源：{item.get('source_type')} / {sources}")
    if not data.get("research_attention"):
        lines.append("- 无。")
    lines += ["", "## 研究篇章建议与待审阅动作", ""]
    for item in data.get("required_actions") or []:
        lines.append(f"- {item}")
    if not data.get("required_actions"):
        lines.append("- 无。")
    lines += ["", "## 带来源的投影状态", ""]
    for field in ("goal", "current_step", "judgment", "breakpoint", "next_steps", "blocker", "main_goal_version"):
        source = (data.get("field_sources") or {}).get(field) or {}
        lines.append(
            f"- {field}：{state.get(field) or '未设置'}｜"
            f"{source.get('event_type') or '无来源'} / {source.get('event_id') or '-'} / "
            f"task={source.get('task_id') or '-'} / stage={source.get('stage_id') or '-'}"
        )
    lines += [
             "", "## 当前工作目标", "", state.get("goal") or "未设置", "", "## 当前判决", "",
             state.get("judgment") or "未设置", "", "## 工作断点", "", state.get("breakpoint") or "未设置",
             "", "## 真实断点", "", git_state_summary(data.get("git_state") or {}),
             "", "## 接下来三步", ""]
    for index, item in enumerate(state.get("next_steps", []), 1):
        lines.append(f"{index}. {item}")
    if not state.get("next_steps"):
        lines.append("无。")
    lines += ["", "## 当前阻塞", "", state.get("blocker") or "无。", "", "## 当前探索", ""]
    for attempt in data.get("active_attempts") or []:
        lines.append(
            f"- `{attempt['branch']}`｜当前：{attempt.get('current_step') or '未设置'}｜"
            f"下一步：{attempt.get('next_step') or '未设置'}｜研究篇章：{attempt.get('stage_id') or '未归属篇章'}"
        )
    if not data.get("active_attempts"):
        lines.append("无。")
    lines += ["", "## 最近交接", ""]
    for item in data["recent_handoffs"][:3]:
        lines.append(f"- {item['occurred_at']}｜{item['task']}｜{item['result']}｜主目标：{item['main_goal_change']}")
    if not data["recent_handoffs"]:
        lines.append("无。")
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
        out_of_scope="修改科研内容或自动提交",
        acceptance=[f"{filename} 已进入科研资料索引"],
        task_size="small",
        git_commit="never",
        track="stable",
        topic=None,
        verification_profile="auto",
        without_stage_reason=None,
    ))


def catalog_auto_finish(success: bool, note: str, evidence: list[str]) -> dict:
    record = read_active()
    return finish_task(argparse.Namespace(
        task_id=record["task_id"],
        result="completed" if success else "failed",
        methods_action="reviewed-no-change",
        main_goal="unchanged",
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
        main_goal_version=None,
        next=None,
        stage_review=None,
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


def program_command(args: argparse.Namespace) -> dict:
    if args.program_command == "migrate-analysis":
        return migrate_analysis(args, catalog_runtime())
    raise WorkflowError(f"未知程序管理命令: {args.program_command}")


def exploration_import(args: argparse.Namespace) -> dict:
    record = read_active()
    if current_branch() != "main" or record["git"]["track"] != "stable":
        raise WorkflowError("exploration import 必须在 main 的稳定任务中运行")
    result = run_git(["show", f"{args.archive_branch}:maintenance/events.jsonl"], check=False)
    if result.returncode != 0:
        raise WorkflowError(f"无法读取归档分支事件日志: {args.archive_branch}")
    branch_events: list[dict] = []
    for number, line in enumerate(result.stdout.splitlines(), 1):
        if line.strip():
            try:
                branch_events.append(validate_event(json.loads(line), line=number))
            except (json.JSONDecodeError, StoreError) as exc:
                raise WorkflowError(str(exc)) from exc
    starts = [event for event in branch_events if event["event_type"] == "attempt.started"]
    states = [event for event in branch_events if event["event_type"] == "attempt.state_changed"]
    archives = [event for event in branch_events if event["event_type"] == "attempt.archived" and event["payload"].get("archive_branch") == args.archive_branch]
    if not starts or not states or not archives:
        raise WorkflowError("归档分支缺少完整的尝试开始、判决或归档事件")
    start, state = starts[-1], states[-1]
    source_task_id = start["payload"].get("source_task_id") or start.get("task_id")
    source_start = next(
        (event for event in branch_events
         if event["event_type"] == "task.started" and event.get("task_id") == source_task_id),
        None,
    )
    goal = start["payload"].get("goal") or (
        source_start["payload"].get("scope") if source_start else ""
    )
    updates = [event for event in branch_events if event["event_type"] == "attempt.updated" and event["payload"].get("attempt_id") == start["payload"]["attempt_id"]]
    evidence = [item for event in updates for item in event["payload"].get("evidence", [])]
    payload = {"exploration_id": start["branch"], "branch": args.archive_branch,
               "goal": goal, "result": state["payload"]["state"],
               "evidence": "; ".join(evidence), "disposition_ref": args.archive_branch}
    persist([emit("exploration.recorded", branch="main", task_id=record["task_id"], payload=payload)])
    return payload


def legacy_rows(path: Path) -> list[list[str]]:
    if not path.is_file():
        return []
    result = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or re.match(r"^\|\s*:?-+", line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and cells[0] not in {"探索简单总结", "ID", "分支", "任务时间（Asia/Shanghai）"}:
            result.append(cells)
    return result


def legacy_event_id(source: str, content: str) -> str:
    return f"legacy-{source}-{hashlib.sha256(content.encode('utf-8')).hexdigest()[:24]}"


def section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\s*$\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1).strip() if match else ""


def migrate_legacy(delete_legacy: bool) -> dict:
    events: list[dict] = []
    change_file = ROOT / "maintenance/change_archive.md"
    for row in legacy_rows(change_file):
        if len(row) >= 5:
            summary, task_id, occurred_at, evidence, result = row[:5]
            events.append(emit("task.finished", branch="main", task_id=task_id, occurred_at=occurred_at,
                               event_id=legacy_event_id("change", "|".join(row)), payload={
                                   "summary": summary, "evidence": evidence, "result": result,
                                   "note": result, "legacy_source": "change_archive.md",
                               }))
    decision_file = ROOT / "maintenance/decision_log.md"
    current_file = ROOT / "maintenance/current_task.md"
    if current_file.is_file():
        text = current_file.read_text(encoding="utf-8")
        last = re.search(r"\*\*最后更新\*\*：([^\n]+)", text)
        status = re.search(r"\*\*当前状态\*\*：([^\n]+)", text)
        version = re.search(r"\*\*主目标版本\*\*：([^\n]+)", text)
        next_text = section(text, "接下来三步")
        next_steps = [re.sub(r"^\d+\.\s*", "", line).strip() for line in next_text.splitlines() if re.match(r"^\d+\.", line)]
        occurred = last.group(1).strip() if last else timestamp()
        payload = {"status": status.group(1).strip() if status else "未知", "main_goal_version": version.group(1).strip() if version else "v1",
                   "goal": section(text, "当前主目标"), "judgment": section(text, "当前判决"),
                   "breakpoint": section(text, "真实断点"), "next_steps": next_steps, "blocker": section(text, "当前阻塞")}
        events.append(emit("legacy.project_state_imported", branch="main", task_id=None, occurred_at=occurred,
                           event_id=legacy_event_id("state", canonical_json(payload)), payload=payload))
        events.append(emit("project.profile_updated", branch="main", task_id=None, occurred_at=occurred,
                           event_id=legacy_event_id("profile", canonical_json(payload)), payload={
                               "description": "", "big_goal": payload["goal"],
                               "main_goal_version": payload["main_goal_version"],
                               "legacy_source": "current_task.md",
                           }))
        for row in legacy_rows(current_file):
            if len(row) >= 4:
                events.append(emit("handoff.recorded", branch="main", task_id=None, occurred_at=row[0],
                                   event_id=legacy_event_id("handoff", "|".join(row)), payload={
                                       "task": row[1], "result": row[2], "main_goal_change": row[3],
                                   }))
    exploration_file = ROOT / "maintenance/exploration_log.md"
    for row in legacy_rows(exploration_file):
        if len(row) >= 5:
            events.append(emit("exploration.recorded", branch="main", task_id=None,
                               occurred_at="1970-01-01 00:00:00（Asia/Shanghai）",
                               event_id=legacy_event_id("exploration", "|".join(row)), payload={
                                   "branch": row[0], "goal": row[1], "result": row[2], "evidence": row[3], "disposition_ref": row[4],
                               }))
    history_files = sorted((state_dir() / "history").glob("*.json")) if (state_dir() / "history").is_dir() else []
    for path in history_files:
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise WorkflowError(f"旧历史 JSON 损坏: {path.name}: {exc}") from exc
        start, end = receipt.get("start", {}), receipt.get("end", {})
        payload = {"summary": start.get("declaration", {}).get("scope", path.stem),
                   "evidence": canonical_json(end.get("git", {})), "result": end.get("result", "unknown"),
                   "note": end.get("note", ""),
                   "started_at": start.get("started_at"), "legacy_source": path.name}
        events.append(emit("task.receipt_imported", branch=start.get("git", {}).get("branch") or "main",
                           task_id=start.get("task_id") or path.stem, occurred_at=end.get("finished_at") or start.get("started_at") or timestamp(),
                           event_id=legacy_event_id("receipt", path.name), payload=payload))
    persist(events)
    legacy_active = state_dir() / "active.json"
    if legacy_active.is_file() and active_row() is None:
        record = json.loads(legacy_active.read_text(encoding="utf-8"))
        record["version"] = 2
        record["git"].setdefault("branch", current_branch())
        record["git"].setdefault("track", classify_branch(record["git"]["branch"])["track"])
        record["git"].setdefault("topic", classify_branch(record["git"]["branch"])["topic"])
        save_active(record)
        persist([emit("task.started", branch=record["git"]["branch"], task_id=record["task_id"],
                      event_id=legacy_event_id("active", record["task_id"]), occurred_at=record["started_at"], payload=record["declaration"])])
    connection = database()
    counts = connection.table_counts(
        ("events", "task_archive", "handoffs", "project_state", "explorations")
    )
    connection.close()
    if delete_legacy:
        for path in (current_file, change_file, decision_file, exploration_file):
            if path.exists():
                path.unlink()
        attempts = ROOT / "maintenance/attempts"
        if attempts.is_dir():
            shutil.rmtree(attempts)
        for path in history_files:
            path.unlink()
        history_dir = state_dir() / "history"
        if history_dir.is_dir() and not any(history_dir.iterdir()):
            history_dir.rmdir()
        if legacy_active.exists():
            legacy_active.unlink()
    return {"migrated_events": len(events), "legacy_history_files": len(history_files), "counts": counts,
            "legacy_deleted": delete_legacy}


def db_command(args: argparse.Namespace) -> dict:
    if args.db_command == "rebuild":
        if active_row() is not None:
            raise WorkflowError("活动任务期间不能手工重建数据库，以免丢失本地文件基线")
        for path in (database_path(), Path(str(database_path()) + "-wal"), Path(str(database_path()) + "-shm")):
            if path.exists():
                path.unlink()
        connection = repository(rebuild(database_path(), journal_path()))
        count = connection.event_count()
        connection.close()
        return {"status": "rebuilt", "events": count}
    if args.db_command == "migrate":
        return migrate_legacy(args.delete_legacy)
    connection = database()
    integrity = connection.integrity()
    event_count = connection.event_count()
    stored = connection.journal_hash()
    connection.close()
    output = {"status": "passed" if integrity == "ok" else integrity, "schema_version": SCHEMA_VERSION,
              "events": event_count, "journal_hash": journal_hash(journal_path()),
              "database_matches_journal": bool(stored and stored == journal_hash(journal_path()))}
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


def _next_dashboard_task_id() -> str:
    date = datetime.now(resolve_timezone(config()["timezone"])).strftime("%Y%m%d")
    prefix = f"{date}_dashboard_"
    connection = database()
    try:
        used = connection.task_ids_like(prefix)
    finally:
        connection.close()
    for index in range(1, 1000):
        candidate = f"{prefix}{index:03d}"
        if candidate not in used:
            return candidate
    raise WorkflowError("当天的 Dashboard 自动任务编号已用尽")


def workflow_hook_installed() -> bool:
    configured = run_git(["config", "--local", "--get", "core.hooksPath"], check=False).stdout.strip()
    registry = registry_for(ROOT)
    if registry and registry.setting("unified"):
        expected = registry.path.parent / "hooks"
        return bool(configured) and (ROOT / configured).resolve() == expected.resolve() and (expected / "pre-commit").is_file()
    return configured == TRACKED_HOOKS_DIR


def dashboard_action_state() -> dict:
    """Return the small mutable-state projection used by Dashboard actions."""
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
        record = read_active()
        active_record = record
        worktree_snapshot = snapshot()
        changed_paths = changed(record.get("baseline", {}), worktree_snapshot)
        active = {
            "task_id": record["task_id"],
            "started_at": record["started_at"],
            "branch": record.get("git", {}).get("branch"),
            "track": record.get("git", {}).get("track"),
            "kind": record.get("declaration", {}).get("kind"),
            "scope": record.get("declaration", {}).get("scope"),
            "state_updated": bool(record.get("state_updated")),
            "base_head": record.get("git", {}).get("base_head"),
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
    git_state = MaintenanceReadModel(
        database_path(), journal_path(), lambda: branch,
    ).git_state(branch_policy()["default_branch"])
    attempt = get_attempt(branch) if classification["kind"] == "exploration" else None
    installed = installed_project_version()
    try:
        health_errors = check_repository()
    except Exception as exc:
        health_errors = [str(exc)]
    connection = database()
    try:
        last_completed = connection.last_completed_task()
    finally:
        connection.close()
    preflight = (
        task_finish_preflight(active_record, current_snapshot=worktree_snapshot)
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
        "journal_hash": journal_hash(journal_path()),
        "git": git_state,
        "attempt": attempt,
        "health_errors": health_errors,
        "finish_preflight": preflight,
        "automatic_verification_suites": list((config().get("verification_commands") or {}).keys()),
        "checkpoint_status": (preflight or {}).get("checkpoint_status", "not-applicable"),
        "last_completed": last_completed,
    }


def _action_namespace(fields: dict, **defaults) -> argparse.Namespace:
    values = {**defaults, **fields}
    for key, value in list(values.items()):
        if value == "":
            values[key] = None
    return argparse.Namespace(**values)


def dashboard_execute_action(
    action_id: str,
    fields: dict,
    progress: callable,
) -> dict | str | list[dict]:
    """Execute a validated action in-process through the existing workflow functions."""
    progress(ActionProgress(action_id, "dispatch", "正在调用共享工作流服务", 35))
    if action_id == "task.start":
        values = dict(fields)
        requested_task_id = values.pop("_task_id", None)
        arguments = _action_namespace(
            values,
            task_id=requested_task_id or _next_dashboard_task_id(), kind="code", acceptance=None,
            out_of_scope=None, topic=None, task_size="small", git_commit="auto", track=None,
            verification_profile="auto", without_stage_reason=None,
        )
        registry = registry_for(ROOT)
        if registry and not registry.task(arguments.task_id):
            from .multi_worktree_commands import start_action
            launched = start_action(ROOT, arguments, requested_task_id)
            if launched is not None:
                return launched
        result = start_task(arguments)
        if registry:
            task = registry.task(result["task_id"])
            result.update(workflow_id=task["workflow_id"], worktree=task["path"],
                          entrypoint=str(Path(registry.setting("primary_root")) / "workflow-monitor.exe"))
        return result
    if action_id == "state.update":
        return state_update(_action_namespace(
            fields, goal=None, judgment=None, breakpoint=None, blocker=None,
            current_step=None, status=None, main_goal_version=None, next=None,
        ))
    if action_id == "attempt.update":
        return attempt_update(_action_namespace(
            fields, hypothesis=None, evidence=None, conclusion=None,
            current_step=None, progress=None, next_step=None,
        ))
    if action_id == "task.finish":
        record = read_active()
        values = dict(fields)
        values.pop("writer_stopped", None)
        requested_task_id = values.pop("_task_id", None)
        return finish_task(_action_namespace(
            values,
            task_id=requested_task_id or record["task_id"], result=None, note=None,
            depends_on=None, deliverable=None, evidence=None, commit_message=None,
            methods_action=None, main_goal=None, attempt_state=None,
            goal=None, judgment=None, breakpoint=None, blocker=None,
            current_step=None, status=None, main_goal_version=None, next=None,
            stage_review=None, hypothesis=None, progress=None, conclusion=None,
            clear=None, stage_update=None, reviews=None,
        ))
    if action_id == "task.recover":
        return task_recover(_action_namespace({}, skip_auto_commit=False, reason=None))
    if action_id == "task.recover_skip_commit":
        return task_recover(_action_namespace(fields, skip_auto_commit=True))
    if action_id == "task.abandon":
        return task_abandon(_action_namespace(fields))
    if action_id == "project.update":
        return project_command(_action_namespace(
            fields, project_command="update", description=None, big_goal=None,
            main_goal_version=None,
        ))
    if action_id == "stage.start":
        return stage_command(_action_namespace(fields, stage_command="start"))
    if action_id == "stage.update":
        return stage_command(_action_namespace(
            fields, stage_command="update", summary=None, current_step=None,
            next_step=None, blocker=None, evidence=None, status=None,
            revision=None, pause_kind=None, pause_note=None,
        ))
    if action_id == "exploration.prepare_pr":
        return prepare_pr()
    if action_id == "exploration.archive":
        return archive_attempt()
    if action_id == "exploration.import":
        return exploration_import(_action_namespace(fields))
    catalog_defaults = {
        "apply": False, "item_id": None, "purpose": None,
        "id": None, "kind": None, "title": None, "summary": None, "path": None,
        "entrypoint": None, "source": None, "tag": None, "meta": None, "status": None,
        "clear_path": False, "clear_summary": False, "clear_source": False,
        "clear_tags": False, "clear_metadata": False, "note": None,
        "root": None, "dry_run": False, "name": None, "query": None,
        "related_to": None, "all": False, "add_tag": None, "remove_tag": None,
    }
    catalog_names = {
        "catalog.reconcile": "reconcile",
        "catalog.add": "add", "catalog.update": "update", "catalog.archive": "archive",
        "catalog.restore": "restore", "catalog.link": "link", "catalog.unlink": "unlink",
        "catalog.scan": "scan", "catalog.ingest": "ingest",
        "catalog.bulk_update": "bulk-update", "catalog.migrate": "migrate-layout",
    }
    if action_id.startswith("catalog.folder."):
        values = {**catalog_defaults, **fields, "catalog_command": "folder", "folder_command": action_id.rsplit(".", 1)[1]}
        return catalog_command(argparse.Namespace(**values), catalog_runtime())
    if action_id in catalog_names:
        values = {**catalog_defaults, **fields, "catalog_command": catalog_names[action_id]}
        if action_id == "catalog.update":
            values["item_id"] = fields["item_id"]
        return catalog_command(argparse.Namespace(**values), catalog_runtime())
    if action_id == "health.check":
        check_repository(raise_on_error=True)
        return {"status": "passed"}
    if action_id == "db.verify":
        return db_command(_action_namespace({}, db_command="verify", delete_legacy=False))
    if action_id == "db.rebuild":
        return db_command(_action_namespace({}, db_command="rebuild", delete_legacy=False))
    if action_id == "db.migrate":
        return db_command(_action_namespace(fields, db_command="migrate", delete_legacy=False))
    if action_id == "install":
        return {"status": install_git_hook(bool(fields.get("force")))}
    if action_id == "update.check":
        return check_latest_update(ROOT)
    if action_id == "update.apply":
        return run_update(ROOT)
    raise WorkflowError(f"未实现的 Dashboard 动作：{action_id}")


def dashboard_action_service() -> WorkflowActionService:
    return build_action_service(
        ROOT, state_provider=dashboard_action_state, executor=dashboard_execute_action,
    )


def cli_shared_action(args: argparse.Namespace) -> tuple[str, dict] | None:
    """Map compatible CLI mutations to the same in-process action executor as Dashboard."""
    action_id: str | None = None
    if args.command == "start":
        action_id = "task.start"
    elif args.command == "end" and not getattr(args, "check_only", False):
        action_id = "task.finish"
    elif args.command == "state":
        action_id = "state.update"
    elif args.command == "attempt" and args.attempt_command == "update":
        action_id = "attempt.update"
    elif args.command == "project" and args.project_command == "update":
        action_id = "project.update"
    elif args.command == "stage" and args.stage_command in {"start", "update"}:
        action_id = f"stage.{args.stage_command}"
    elif args.command == "task":
        if args.task_command in {"pause", "resume", "heartbeat"} or getattr(args, "task_id", None):
            return None
        if args.task_command == "abandon":
            action_id = "task.abandon"
        elif args.skip_auto_commit:
            action_id = "task.recover_skip_commit"
        else:
            action_id = "task.recover"
    elif args.command == "prepare-pr":
        action_id = "exploration.prepare_pr"
    elif args.command == "archive-attempt":
        action_id = "exploration.archive"
    elif args.command == "exploration" and args.exploration_command == "import":
        action_id = "exploration.import"
    if action_id is None:
        return None
    names = {field.name for field in action_spec(action_id).fields}
    fields = {
        name: getattr(args, name)
        for name in names
        if hasattr(args, name) and getattr(args, name) is not None
    }
    extra = ("stage", "new_stage", "previous_stage") if args.command == "start" else (
        "hypothesis", "progress", "conclusion", "clear", "stage_update", "check_only", "reviews") if args.command == "end" else ()
    for name in extra:
        if hasattr(args, name):
            fields[name] = getattr(args, name)
    if args.command in {"start", "end"}:
        fields["_task_id"] = args.task_id
    if action_id == "task.finish":
        fields["writer_stopped"] = True
    return action_id, fields
