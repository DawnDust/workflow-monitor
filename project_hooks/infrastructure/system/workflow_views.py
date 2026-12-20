"""Clone-wide workflow views and explicit closure of saved explorations."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from ...core.events import new_event
from ...core.lifecycle import lifecycle_step
from ..git import client as git
from ..git.worktrees import repository_context, list_worktrees
from ..persistence.project_registry import OCCUPIED, RegistryError, registry_for
from ..persistence.read_model import MaintenanceReadModel
from ..persistence.store import load_events, sync_registry_events
from ..persistence.transaction import mutation_lock, read_writer_lock
from . import multi_worktree as service


def primary_root(root):
    marker = root / ".git"
    if not marker.exists() or (marker.is_dir() and not (marker / "commondir").exists()):
        return root
    return Path(list_worktrees(root)[0]["path"])


def _is_under_worktrees_dir(root: Path, candidate: Path) -> bool:
    try:
        resolved = candidate.resolve()
        root_resolved = root.resolve()
        return resolved != root_resolved and resolved.is_relative_to((root_resolved / ".worktrees").resolve())
    except OSError:
        return False


def _stale_worktree_path(root: Path, workflow: dict, trees: list[dict]) -> Path | None:
    if workflow.get("status") != "archived" or workflow.get("workflow_id") == "main":
        return None
    wf_path = Path(workflow["path"]) if workflow.get("path") else None
    if wf_path is not None and wf_path.is_dir() and _is_under_worktrees_dir(root, wf_path):
        return wf_path
    branches = {b for b in (workflow.get("branch"), workflow.get("archive_branch")) if b}
    for tree in trees:
        if tree.get("bare"):
            continue
        tree_path = Path(tree["path"])
        if tree.get("branch") in branches and tree_path.is_dir() and _is_under_worktrees_dir(root, tree_path):
            return tree_path
    return None


def project_snapshot(root, *, local_context=None, sync=False, known_primary=False):
    if not known_primary:
        root = primary_root(root)
    registry = registry_for(root) if (root / ".git").exists() else None
    monitor = service.snapshot(root, sync=sync, registry=registry) if registry else None
    tasks = (monitor or {}).get("tasks", [])
    raw_trees = (monitor or {}).get("worktrees")
    if raw_trees is None:
        raw_trees = list_worktrees(root) if (root / ".git").exists() else []
    workflows = registry.workflows() if registry else []
    if not workflows:
        workflows = [{"workflow_id": "main", "branch": "main", "track": "stable",
                      "path": str(root), "status": "open"}]
    if not registry and local_context and local_context.get("active_task"):
        active = local_context["active_task"]
        tasks = [{**active, "workflow_id": "main", "status": "active", "worktree": str(root),
                  "current_step": (local_context.get("state") or {}).get("current_step")}]
    grouped = {}
    for task in tasks:
        grouped.setdefault(task.get("workflow_id") or ("main" if task["branch"] == "main" else task["branch"]), []).append(task)
    managed_paths: set[str] = {str(root.resolve()).casefold()}
    for workflow in workflows:
        group = grouped.get(workflow["workflow_id"], [])
        active = next((task for task in group if task["status"] in OCCUPIED), None)
        workflow["managed"] = True
        workflow["task_count"] = len(group)
        workflow["current_task"] = active
        workflow["last_task"] = group[-1] if group else None
        if workflow.get("path"):
            try:
                managed_paths.add(str(Path(workflow["path"]).resolve()).casefold())
            except OSError:
                pass
        if "closure_json" in workflow:
            closure = workflow.pop("closure_json")
            workflow["closure"] = json.loads(closure) if closure else None
        stale = _stale_worktree_path(root, workflow, raw_trees)
        if stale is not None:
            workflow["stale_worktree_dir"] = True
            workflow["remediation_command"] = f"workflow close {workflow['workflow_id']} --cleanup --confirmed"
            if not workflow.get("path"):
                workflow["stale_worktree_path"] = str(stale)
            try:
                managed_paths.add(str(stale.resolve()).casefold())
            except OSError:
                pass
        else:
            workflow["stale_worktree_dir"] = False
    enriched_trees = []
    external_worktrees = []
    for tree in raw_trees:
        if tree.get("bare"):
            continue
        tree_copy = dict(tree)
        try:
            tree_key = str(Path(tree["path"]).resolve()).casefold()
        except OSError:
            tree_key = str(tree.get("path", "")).casefold()
        is_managed = tree_key in managed_paths
        tree_copy["managed"] = is_managed
        if not is_managed:
            tree_copy["status"] = "external"
            branch = tree.get("branch") or ""
            external_worktrees.append(tree_copy)
            workflows.append({
                "workflow_id": f"external:{branch or Path(tree['path']).name}",
                "branch": branch,
                "path": tree["path"],
                "status": "external",
                "managed": False,
                "track": None,
                "task_count": 0,
                "current_task": None,
                "last_task": None,
                "stale_worktree_dir": False,
            })
        enriched_trees.append(tree_copy)
    return {**(monitor or {}), "enabled": bool(registry), "unified": bool(registry and registry.setting("unified")),
            "tasks": tasks, "workflows": workflows, "worktrees": enriched_trees,
            "external_worktrees": external_worktrees,
            "pending_events": (monitor or {}).get("pending_events", 0)}


def checkout_model(root, branch):
    config = service.settings(root)
    store = config["maintenance_store"]
    return MaintenanceReadModel(root / store["database"], root / store["journal"], lambda: branch, repo=root)


def branch_events(root, workflow):
    branch = workflow.get("archive_branch") or workflow["branch"]
    path = Path(workflow["path"]) if workflow.get("path") else None
    if path and service.owns_checkout(root, {**workflow, "branch": branch}):
        return load_events(path / service.settings(path)["maintenance_store"]["journal"])
    relative = service.settings(root)["maintenance_store"]["journal"]
    result = git.run(root, ["show", f"refs/heads/{branch}:{relative}"], check=False)
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()] if result.returncode == 0 else []


def workflow_snapshot(root, workflow_id, task_id=None):
    root = primary_root(root)
    registry = registry_for(root)
    workspace = None
    row = registry.workflow(workflow_id) if registry else None
    if not row and workflow_id == "main":
        branch = git.current_branch(root) or "main"
        row = {"workflow_id": "main", "branch": branch, "path": str(root), "status": "open",
               "track": "stable", "worktree_id": "main"}
    if not row:
        raise RegistryError("找不到工作流: " + workflow_id)
    row = dict(row)
    trees = list_worktrees(root) if (root / ".git").exists() else []
    stale = _stale_worktree_path(root, row, trees)
    if stale is not None:
        row["stale_worktree_dir"] = True
        row["remediation_command"] = f"workflow close {workflow_id} --cleanup --confirmed"
    else:
        row["stale_worktree_dir"] = False
    branch = row.get("archive_branch") or row["branch"]
    if service.owns_checkout(root, {**row, "branch": branch}):
        workspace = Path(row["path"])
    events = {event["event_id"]: event for event in branch_events(root, row)}
    if registry:
        for event in registry.events():
            if event["branch"] in {row["branch"], branch}:
                events.setdefault(event["event_id"], event)
    by_task = {}
    for event in sorted(events.values(), key=lambda item: item["occurred_at"]):
        if event["branch"] not in {row["branch"], branch} or not event.get("task_id"):
            continue
        by_task.setdefault(event["task_id"], []).append(event)
    rows = {task["task_id"]: task for task in (registry.tasks() if registry else [])
            if task.get("workflow_id") == workflow_id}
    history = []
    for key in list(dict.fromkeys([*by_task, *rows])):
        history.append(history_entry(key, rows.get(key), by_task.get(key, [])))
    history.sort(key=lambda task: (task["started_at"], task["task_id"]), reverse=True)
    current = next((task for task in history if task["status"] in OCCUPIED), None)
    selected = next((task for task in history if task["task_id"] == task_id), None) if task_id else current or next(iter(history), None)
    if task_id and not selected:
        raise RegistryError("所选任务不属于当前工作流")
    result = {"workflow": row, "task": selected, "history": history, "workspace_available": bool(workspace),
              "context": {}, "action_matrix": {"state": {}}, "changes": []}
    if workspace:
        model = checkout_model(workspace, branch)
        if (current is not None and selected is current) or selected is None:
            context = model.context(branch)
            active = context.get("active_task")
            state = {"active_task": active, "git": context["git_state"],
                     "dirty_paths": git.dirty_paths(workspace), "changed_paths": (active or {}).get("changed_paths", []),
                     "writer_lock": read_writer_lock(workspace / service.settings(workspace).get("state_dir", ".project_hooks"))}
            state["lifecycle_step"] = lifecycle_step({**context, **state})
            result.update(context=context, action_matrix={"state": state})
        elif selected:
            result["context"] = {"verification": {"accepted": selected["verification"]}}
        if row.get("base_commit"):
            changed = git.run(workspace, ["diff", "--name-status", "-z", "--no-renames", row["base_commit"], "--"], check=False)
            fields = changed.stdout.rstrip("\0").split("\0") if changed.stdout else []
            result["changes"] = [{"kind": kind, "path": path} for kind, path in zip(fields[::2], fields[1::2])
                                 if path != "maintenance/events.jsonl"]
            result["changes"].extend({"kind": "?", "path": path} for path in git.run(
                workspace, ["ls-files", "--others", "--exclude-standard", "-z"]).stdout.split("\0") if path)
    if selected and not result["context"]:
        result["context"] = {"verification": {"accepted": selected["verification"]}}
    return result


def history_entry(task_id, row, events):
    start = next((event for event in events if event["event_type"] == "task.started"), None)
    finish = next((event for event in reversed(events) if event["event_type"] == "task.finished"), None)
    finish_values = finish["payload"] if finish else {}
    state = json.loads(row["state_json"]) if row else {}
    record = state.get("record", {})
    evidence = []
    for event in events:
        values = event["payload"].get("evidence") or []
        evidence.extend([values] if isinstance(values, str) else values)
    return {"task_id": task_id, "started_at": (row or {}).get("started_at") or (start or events[0])["occurred_at"],
            "finished_at": finish["occurred_at"] if finish else None,
            "status": (row or {}).get("status") or ("completed" if finish else "historical"),
            "result": finish_values.get("result"), "note": finish_values.get("note"),
            "scope": (start or {}).get("payload", {}).get("scope") or record.get("declaration", {}).get("scope"),
            "verification": finish_values.get("verification", []),
            "checkpoint": record.get("checkpoint", {}), "evidence": list(dict.fromkeys(evidence))}


def close_workflow(root, workflow_id, *, cleanup=False, confirmed=False, force=False):
    root = primary_root(root)
    registry = registry_for(root)
    lock_dir = repository_context(root).shared_dir
    if not confirmed:
        return closure_preview(root, registry, workflow_id, cleanup, force=force)
    with mutation_lock(lock_dir, command="workflow.close"):
        plan = closure_preview(root, registry, workflow_id, cleanup, force=force)
        if plan["blockers"]:
            raise RegistryError("工作流收尾受阻: " + " | ".join(plan["blockers"]))
        path = Path(plan["worktree"]) if plan["worktree"] else None
        if path and path.is_dir():
            state_dir = path / service.settings(path).get("state_dir", ".project_hooks")
            with mutation_lock(state_dir, command="workflow.close", timeout=0.25):
                plan = closure_preview(root, registry, workflow_id, cleanup, force=force)
                if plan["blockers"]:
                    raise RegistryError("工作流收尾受阻: " + " | ".join(plan["blockers"]))
                return apply_closure(root, registry, plan, force=force)
        return apply_closure(root, registry, plan, force=force)


def _branch_ref_exists(root, branch):
    if not branch:
        return False
    return any(
        git.run(root, ["show-ref", "--verify", "--quiet", ref], check=False).returncode == 0
        for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}")
    )


def _main_journal_events(root):
    relative = service.settings(root)["maintenance_store"]["journal"]
    if (git.current_branch(root) or "main") == "main" and (root / relative).is_file():
        return load_events(root / relative)
    result = git.run(root, ["show", f"refs/heads/main:{relative}"], check=False)
    if result.returncode != 0:
        return []
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def _merged_in_main_journal(root, workflow_id):
    return any(
        (
            event["event_type"] == "attempt.state_changed"
            and event["payload"].get("attempt_id") == workflow_id
            and event["payload"].get("state") == "validated"
        ) or (
            event["event_type"] == "exploration.recorded"
            and event["payload"].get("attempt_id") == workflow_id
            and event["payload"].get("result") == "validated"
        )
        for event in _main_journal_events(root)
    )


DISPOSABLE_CACHE_DIRS = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
})
DISPOSABLE_CACHE_SUFFIXES = (".pyc", ".pyo")
DISPOSABLE_ROOT_FILES = frozenset({"workflow-monitor.exe"})
PROTECTED_IGNORED_ROOTS = frozenset({".venv", "build", "dist", "diagnostics-export"})


def _is_disposable_ignored(relative_path: str) -> bool:
    """Return True only for unambiguously regenerable runtime/test caches.

    Protected directories such as .venv/, build/, dist/, diagnostics-export/, and any
    user-ignored research output paths intentionally return False.
    """
    normalized = relative_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    parts = tuple(part for part in normalized.split("/") if part and part != ".")
    if not parts or parts[0] in PROTECTED_IGNORED_ROOTS:
        return False
    if any(part in DISPOSABLE_CACHE_DIRS for part in parts[:-1]):
        return True
    filename = parts[-1]
    lower_name = filename.lower()
    if lower_name.endswith(DISPOSABLE_CACHE_SUFFIXES):
        return True
    if filename == ".coverage" or filename.startswith(".coverage."):
        return True
    if len(parts) == 1 and lower_name in DISPOSABLE_ROOT_FILES:
        return True
    return False


def closure_preview(root, registry, workflow_id, cleanup, *, force=False):
    row = registry.workflow(workflow_id) if registry else None
    if not row or workflow_id == "main":
        raise RegistryError("请选择有效探索工作流")
    branch, archived = row["branch"], row.get("archive_branch")
    target = archived or "archive/" + branch
    path = Path(row["path"]) if row["path"] else None
    blockers = []
    if any(task.get("workflow_id") == workflow_id and task["status"] in OCCUPIED for task in registry.tasks()):
        blockers.append("存在未结束任务")
    if any(item["worktree_id"] == row["worktree_id"] for item in registry.pending()):
        blockers.append("审计事件尚未同步")
    ref = archived or branch
    tip = git.run(root, ["rev-parse", "--verify", f"refs/heads/{ref}"], check=False)
    if tip.returncode and row["status"] == "closing":
        ref = target
        tip = git.run(root, ["rev-parse", "--verify", f"refs/heads/{ref}"], check=False)
    events = branch_events(root, {**row, "archive_branch": ref if ref != branch else None})
    verdict = next((event["payload"].get("state") for event in reversed(events)
                    if event["event_type"] == "attempt.state_changed" and event["payload"].get("attempt_id") == workflow_id), None)
    if verdict is None and tip.returncode != 0 and path is None:
        for fallback in (registry.events(), _main_journal_events(root)):
            verdict = next((event["payload"].get("state") for event in reversed(fallback)
                            if event["event_type"] == "attempt.state_changed" and event["payload"].get("attempt_id") == workflow_id), None)
            if verdict is not None:
                break
    integration = None
    commit = tip.stdout.strip() if tip.returncode == 0 else ""
    branchless_closure = False
    if row["status"] in {"closing", "archived"} and row.get("closure_json"):
        previous = json.loads(row["closure_json"])
        integration, verdict = previous.get("integration"), previous.get("verdict")
        if previous["commit"] == "" and previous.get("archive_branch") is None and tip.returncode != 0:
            target = None
            branchless_closure = True
        elif tip.returncode != 0:
            blockers.append("缺少可保存的分支提交")
        elif previous["commit"] != commit:
            blockers.append("分支提交在收尾过程中发生变化")
    elif tip.returncode != 0:
        if path is None and not blockers and not _branch_ref_exists(root, ref) and _merged_in_main_journal(root, workflow_id):
            verdict = "validated"
            integration = {"state": "merged", "evidence": "journal"}
            commit = ""
            target = None
            branchless_closure = True
        elif path is None and not blockers and verdict in {"negative", "inconclusive", "paused"}:
            commit = ""
            target = None
            branchless_closure = True
        else:
            blockers.append("缺少可保存的分支提交")
            if verdict not in {"negative", "inconclusive", "paused"} and row["status"] != "archived":
                blockers.append("请先结束任务并保存探索结论")
    elif verdict == "validated" and tip.returncode == 0:
        event = next(
            (event for event in reversed(events)
             if (
                 event["event_type"] == "attempt.state_changed"
                 and event["payload"].get("attempt_id") == workflow_id
                 and event["payload"].get("state") == "validated"
             ) or (
                 event["event_type"] == "exploration.recorded"
                 and event["payload"].get("attempt_id") == workflow_id
                 and event["payload"].get("result") == "validated"
             )),
            None,
        )
        if event:
            integration = git.integration_evidence(root, "main", ref, required_path=service.settings(root)["maintenance_store"]["journal"],
                                                   required_text=event["event_id"])
        if not integration or integration["state"] != "merged":
            blockers.append("主线尚无完整集成证据")
    elif verdict not in {"negative", "inconclusive", "paused"} and row["status"] != "archived":
        blockers.append("请先结束任务并保存探索结论")
    if not branchless_closure and row["status"] == "open" and target and target != ref and git.run(root, ["show-ref", "--verify", "--quiet", "refs/heads/" + target], check=False).returncode == 0:
        blockers.append("归档分支名已存在")
    ignored, disposable_ignored, changes = [], [], []
    if path and path.is_dir():
        if not service.owns_checkout(root, {**row, "branch": ref}):
            blockers.append("工作区身份与分支不一致")
        else:
            changes = git.dirty_paths(path)
            state_prefix = service.settings(path).get("state_dir", ".project_hooks").replace("\\", "/").strip("/") + "/"
            for raw_name in git.run(path, ["ls-files", "--others", "--ignored", "--exclude-standard", "-z"]).stdout.split("\0"):
                name = raw_name.replace("\\", "/")
                if not name or name.startswith(state_prefix):
                    continue
                if _is_disposable_ignored(name):
                    disposable_ignored.append(name)
                else:
                    ignored.append(name)
            if not force and (changes or (cleanup and ignored)):
                blockers.append("先保存已修改、未跟踪或被忽略的工作成果")
    elif path and row["status"] == "open":
        blockers.append("工作区位置失效")
    return {"workflow_id": workflow_id, "branch": ref, "archive_branch": target, "worktree": str(path) if path else None,
            "commit": commit, "cleanup": cleanup, "force": force, "verdict": verdict, "integration": integration,
            "uncommitted": changes, "ignored": ignored, "disposable_ignored": disposable_ignored,
            "blockers": blockers, "confirmation_required": True}


def apply_closure(root, registry, plan, *, force=False):
    workflow_id = plan["workflow_id"]
    row = registry.workflow(workflow_id)
    path = Path(plan["worktree"]) if plan["worktree"] else None
    cleanup = plan["cleanup"]
    if path and path.is_dir() and cleanup and (path == root or not _is_under_worktrees_dir(root, path)):
        raise RegistryError("只能清理项目管理目录中的工作区")
    if row["status"] != "archived":
        registry.set_closure(workflow_id, "closing", plan)
    if cleanup and path and path.is_dir():
        registered_paths = {
            str(Path(tree["path"]).resolve()).casefold()
            for tree in list_worktrees(root)
            if not tree.get("bare")
        }
        if str(path.resolve()).casefold() in registered_paths:
            remove_args = ["worktree", "remove", *(["--force"] if force else []), str(path)]
            git.run(root, remove_args)
        elif force and row["status"] == "archived":
            shutil.rmtree(path)
        else:
            git.run(root, ["worktree", "remove", str(path)])
        registry.set_workflow_location(workflow_id, None, None)
    branchless = plan["commit"] == "" and plan["archive_branch"] is None
    if not branchless and plan["branch"] != plan["archive_branch"]:
        if path and path.is_dir():
            git.run(path, ["branch", "-m", plan["archive_branch"]])
        else:
            git.run(root, ["branch", "-m", plan["branch"], plan["archive_branch"]])
    if row["status"] != "archived":
        if not branchless:
            event = new_event("attempt.archived", branch=row["branch"], task_id=None,
                              payload={"attempt_id": workflow_id, "archive_branch": plan["archive_branch"],
                                       "commit": plan["commit"], "integration": plan["integration"]},
                              timezone=service.settings(root)["timezone"],
                              event_id="workflow-close-" + workflow_id + "-" + plan["commit"])
            if not any(previous["event_id"] == event["event_id"] for previous in registry.events()):
                registry.record_events(root, [event])
        registry.set_closure(workflow_id, "archived", plan, plan["archive_branch"])
        if not branchless:
            sync_registry_events(registry)
    elif cleanup and path and not path.exists():
        registry.set_closure(workflow_id, "archived", plan, plan["archive_branch"])
    return {**plan, "status": "archived", "removed": bool(cleanup and path and not path.exists())}
