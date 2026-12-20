"""CLI adapters for shared worktree services; ordinary single-tree commands stay intact."""

from __future__ import annotations

import json
from pathlib import Path

from ...core.events import new_event
from ...infrastructure.git.worktrees import repository_context
from ...infrastructure.persistence.project_registry import registry_for, RegistryError
from ...infrastructure.persistence.store import sync_registry_events
from ...infrastructure.system import multi_worktree as service


def project_markdown(data):
    lines = ["# 项目并行任务", "", "|任务|状态|工作树|分支|当前步骤|最近更新|工作区|核实状态|", "|---|---|---|---|---|---|---|---|"]
    for item in data["tasks"]:
        values = [item["task_id"], item["status"], item["worktree"], item["branch"], item["current_step"], item["updated_at"], item["workspace"], "；".join(item["issues"]) or "正常"]
        lines.append("|" + "|".join(str(value).replace("|", "\\|").replace("\n", " ") for value in values) + "|")
    lines.extend(["", f"待同步事件：{data['pending_events']}", ""])
    return "\n".join(lines) + "\n"


def _compact_workflow_item(item: dict) -> dict:
    active = item.get("current_task")
    entry = {
        "workflow_id": item.get("workflow_id"),
        "branch": item.get("archive_branch") or item.get("branch"),
        "track": item.get("track"),
        "status": item.get("status"),
        "path": item.get("path"),
        "task_count": item.get("task_count", 0),
        "current_task": {
            "task_id": active.get("task_id"),
            "status": active.get("status"),
            "current_step": active.get("current_step"),
        } if active else None,
    }
    if item.get("managed") is False:
        entry["managed"] = False
    if item.get("stale_worktree_dir"):
        entry["stale_worktree_dir"] = True
        if item.get("remediation_command"):
            entry["remediation_command"] = item["remediation_command"]
    return {k: v for k, v in entry.items() if k == "current_task" or v is not None}


def _compact_workflow_show(data: dict) -> dict:
    wf = dict(data.get("workflow") or {})
    wf.pop("closure_json", None)
    task = data.get("task")
    compact_task = {
        k: v for k, v in (task or {}).items()
        if k in {"task_id", "status", "result", "scope", "note", "started_at", "finished_at", "checkpoint"} and v not in (None, {}, [])
    } if task else None
    history = [
        {k: v for k, v in h.items() if k in {"task_id", "status", "result", "scope", "finished_at"} and v is not None}
        for h in (data.get("history") or [])[:5]
    ]
    changes = data.get("changes") or []
    state = (data.get("action_matrix") or {}).get("state") or {}
    result = {
        "workflow": wf,
        "workspace_available": bool(data.get("workspace_available")),
        "task": compact_task,
        "history_count": len(data.get("history") or []),
        "recent_history": history,
        "changes_count": len(changes),
        "changes": changes[:20],
    }
    if state.get("lifecycle_step"):
        result["lifecycle_step"] = state["lifecycle_step"]
    return result


def dispatch(runtime, args):
    root = runtime.ROOT
    if args.command == "worktree" and args.worktree_command == "enable":
        return True, service.enable(root, apply=args.apply)
    if args.command == "worktree" and args.worktree_command == "migrate":
        from ...infrastructure.system.worktree_migration import plan_migration, migrate_project
        return True, migrate_project(root) if args.apply else plan_migration(root)
    if args.command == "workflow":
        from ...infrastructure.system.workflow_views import project_snapshot, workflow_snapshot, close_workflow
        if args.workflow_command == "list":
            workflows = project_snapshot(root)["workflows"]
            if getattr(args, "full", False):
                return True, workflows
            return True, [_compact_workflow_item(item) for item in workflows if item.get("status") != "archived"]
        if args.workflow_command == "show":
            detail = workflow_snapshot(root, args.workflow_id)
            return True, detail if getattr(args, "full", False) else _compact_workflow_show(detail)
        return True, close_workflow(
            root,
            args.workflow_id,
            cleanup=args.cleanup,
            confirmed=args.confirmed,
            force=getattr(args, "force", False),
        )
    if args.command == "worktree" and args.worktree_command == "list":
        registry = registry_for(root)
        if not registry:
            return True, [{"worktree_id": "main", "branch": runtime.current_branch(), "path": str(root)}]
        return True, service.list_worktrees(root)
    registry = registry_for(root)
    relevant = args.command in {"worktree", "events"} or (args.command in {"status", "context"} and args.all) or (args.command == "task" and (registry or args.task_command in {"pause", "resume", "heartbeat"} or getattr(args, "task_id", None)))
    if not relevant:
        return False, None
    if not registry:
        raise RegistryError("请先 worktree enable --check，再显式 --apply 启用")
    if args.command == "events":
        return True, {"sync_failures": sync_registry_events(registry), "pending_events": len(registry.pending())}
    if args.command == "worktree" and args.worktree_command == "remove":
        if registry.setting("unified"):
            from ...infrastructure.system.workflow_views import close_workflow
            task = registry.task(args.task_id)
            if not task:
                raise RegistryError("任务不存在")
            closed = close_workflow(root, task["workflow_id"], cleanup=True, confirmed=args.confirmed)
            return True, {
                **closed,
                "deprecated_alias": "worktree remove",
                "replacement": f"workflow close {task['workflow_id']} --cleanup --confirmed",
            }
        return True, service.remove(root, args.task_id, confirmed=args.confirmed)
    if args.command == "task":
        task = registry.task(args.task_id) if args.task_id else registry.active(root)
        if not task:
            raise RegistryError("没有指定的未结束任务")
        task_id, path = task["task_id"], Path(task["path"])
        if args.task_command == "recover" and task["worktree_id"] == repository_context(root).worktree_id and path.resolve() != root.resolve():
            registry.relocate(root, task_id)
            task, path = registry.task(task_id), root
        if args.task_command == "heartbeat":
            registry.heartbeat(task_id, service.process_identity(args.owner_pid) if args.owner_pid else None)
            return True, {"task_id": task_id, "updated_at": registry.task(task_id)["updated_at"]}
        if args.task_command in {"pause", "resume"}:
            return True, service.change_lifecycle(root, task_id, "paused" if args.task_command == "pause" else "active", reason=args.reason or "显式恢复任务", next_steps=args.next)
        if args.task_command == "recover" and not json.loads(task["state_json"]).get("record"):
            return True, service.recover_start(root, task)
        if args.task_command == "abandon" and (not path.is_dir() or not json.loads(task["state_json"]).get("record")):
            evidence = "工作树路径失效；保留历史记录" if not path.is_dir() else "启动未完成，已按用户请求放弃"
            event = new_event("task.finished", branch=task["branch"], task_id=task_id, payload={"result": "abandoned", "note": args.reason, "evidence": evidence}, timezone=runtime.config()["timezone"])
            registry.record_events(path, [event], worktree_id=task["worktree_id"])
            if path.is_dir():
                sync_registry_events(registry)
            return True, {"task_id": task_id, "state": "abandoned", "pending_events": len(registry.pending())}
        if path.resolve() != root.resolve():
            return True, service.forward_task_command(
                path,
                args.task_command,
                reason=getattr(args, "reason", None),
                skip_auto_commit=bool(getattr(args, "skip_auto_commit", False)),
            )
        if args.task_command == "recover":
            return True, runtime.task_recover(args)
        return True, runtime.task_abandon(args)
    data = service.snapshot(root)
    if args.command == "status" and not getattr(args, "full", False):
        occupied = [
            {
                k: t.get(k)
                for k in ("task_id", "workflow_id", "branch", "status", "current_step", "workspace", "issues")
                if k != "issues" or t.get("issues")
            }
            for t in (data.get("tasks") or [])
            if t.get("status") in service.OCCUPIED
        ]
        compact = {
            "enabled": data.get("enabled"),
            "tasks": occupied,
            "worktree_count": len(data.get("worktrees") or []),
            "pending_events": data.get("pending_events", 0),
        }
        if data.get("external_worktrees"):
            compact["external_worktrees"] = [
                {
                    "path": item.get("path"),
                    "branch": item.get("branch"),
                    "status": item.get("status", "external"),
                    "managed": False,
                }
                for item in data["external_worktrees"]
            ]
        if data.get("sync_failures"):
            compact["sync_failures"] = data["sync_failures"]
        return True, compact
    return True, project_markdown(data) if args.command == "context" and args.format == "markdown" else data
