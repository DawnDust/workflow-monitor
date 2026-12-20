"""Read only the data used by the selected 4-page Dashboard view (strictly read-only)."""

import json
import os
from pathlib import Path
import subprocess

from ..config_paths import resolve_config_path
from ..git import client as git
from ..git.worktrees import repository_context
from ..persistence.project_registry import registry_for
from .resource_layout import IGNORED_DIRECTORY_NAMES, catalog_ignore_rules, _matches_dir_glob
from .workflow_views import _branch_ref_exists, branch_events, history_entry, primary_root, project_snapshot


DASHBOARD_VIEWS = frozenset({"overview", "workspaces", "resources", "settings"})


def file_revision(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_ctime_ns, info.st_size
    except FileNotFoundError:
        return None


def _workflow_lifecycle_step(active, dirty, issues):
    """Project live workflow lifecycle summary from active task and workspace health."""
    if not active:
        return {"key": "idle", "label": "空闲", "index": 0, "needs_recovery": False}
    status = active.get("status")
    if status == "starting":
        return {"key": "starting", "label": "周期已建立", "index": 1, "needs_recovery": True}
    if status == "finishing":
        return {"key": "finishing", "label": "正在收尾", "index": 6, "needs_recovery": True}
    if status == "paused":
        return {"key": "paused", "label": "已暂停", "index": 2, "needs_recovery": False}
    if status == "blocked":
        return {"key": "blocked", "label": "受阻", "index": 2, "needs_recovery": False}
    if status == "active":
        has_step = bool((active.get("checkpoint") or {}).get("current_step") or active.get("current_step"))
        if has_step:
            if active.get("verification") == "normal" and not dirty and not issues:
                return {"key": "ready", "label": "门禁已通过", "index": 5, "needs_recovery": False}
            return {"key": "progress-recorded", "label": "进展已记录", "index": 3, "needs_recovery": False}
        return {"key": "working", "label": "工作中", "index": 2, "needs_recovery": False}
    return {"key": "working", "label": "工作中", "index": 2, "needs_recovery": False}


class DashboardViews:
    def __init__(self, root, model, search=None, diagnostics=None):
        self.root = root
        self.model = model
        self.search = search
        self.diagnostics = diagnostics or (lambda: {})
        self.overview_revision = None
        self.overview = None
        self.workspaces_revision = None
        self._workspaces_cache = None
        self.resources_revision = None
        self._resources_cache = None
        self._building_overview = None

    def revision(self):
        paths = [
            self.model.journal_path,
            self.model.database_path,
            resolve_config_path(self.root),
            self.root / ".project_hooks" / "active_task.json",
        ]
        marker = self.root / ".git"
        if marker.exists():
            git_context = repository_context(self.root)
            registry = git_context.shared_dir / "registry.sqlite3"
            paths.extend((
                git_context.git_dir / "HEAD",
                git_context.git_dir / "index",
                registry,
                registry.with_name(registry.name + "-wal"),
            ))
        return tuple(file_revision(path) for path in paths)

    def _workspaces_revision(self):
        parts = [self.revision()]
        worktrees_dir = self.root / ".worktrees"
        parts.append(file_revision(worktrees_dir))
        if worktrees_dir.is_dir():
            try:
                for entry in sorted(worktrees_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if not entry.is_dir():
                        continue
                    parts.append((entry.name, file_revision(entry)))
                    if (entry / ".git").exists():
                        try:
                            ctx = repository_context(entry)
                            parts.append((
                                file_revision(ctx.git_dir / "HEAD"),
                                file_revision(ctx.git_dir / "index"),
                            ))
                        except (OSError, RuntimeError, ValueError):
                            pass
            except OSError:
                pass
        return tuple(parts)

    def _resources_revision(self):
        cfg = self.model._effective_config() if hasattr(self.model, "_effective_config") else {}
        dir_globs, extensions = catalog_ignore_rules(cfg)
        base = self.root / "resources"
        entries = []
        if base.is_dir():
            for current, dirs, files in os.walk(base, followlinks=False):
                current_path = Path(current)
                dirs[:] = sorted(
                    name for name in dirs
                    if name.casefold() not in IGNORED_DIRECTORY_NAMES
                    and not (dir_globs and _matches_dir_glob(name, dir_globs))
                    and not (current_path == base and name.casefold() == "analysis")
                    and not (current_path / name).is_symlink()
                    and not (current_path / name).is_junction()
                )
                for name in sorted(files):
                    if extensions and Path(name).suffix.casefold() in extensions:
                        continue
                    file_path = current_path / name
                    try:
                        stat = file_path.stat()
                        rel = file_path.relative_to(base).as_posix()
                        entries.append((rel, stat.st_mtime_ns, stat.st_size))
                    except OSError:
                        continue
        return (
            file_revision(self.model.journal_path),
            file_revision(self.model.database_path),
            file_revision(resolve_config_path(self.root)),
            dir_globs,
            extensions,
            tuple(entries),
        )

    def overview_branch(self):
        try:
            head = repository_context(self.root).git_dir / "HEAD"
            branch = head.read_text(encoding="utf-8").strip()
            if branch.startswith("ref: refs/heads/"):
                return branch.removeprefix("ref: refs/heads/")
        except (OSError, RuntimeError, ValueError):
            pass
        return self.model.branch_provider()

    def load(self, view, *, force=False):
        if view == "overview":
            revision = self.revision()
            if force or self.overview is None or revision != self.overview_revision:
                overview = self.model.dashboard_overview(self.overview_branch())
                self._building_overview = overview
                try:
                    overview["overview_signals"] = self._overview_signals(overview)
                finally:
                    self._building_overview = None
                self.overview = overview
                self.overview_revision = self.revision()
            return dict(self.overview)
        if view == "workspaces":
            return {"branch": self.overview_branch(), "project_monitor": self.workspaces(force=force)}
        if view == "resources":
            revision = self._resources_revision()
            if force or self._resources_cache is None or revision != self.resources_revision:
                self._resources_cache = self.model.dashboard_snapshot(view="resources")
                self.resources_revision = revision
            return dict(self._resources_cache)
        result = self.model.dashboard_snapshot(view=view)
        if view == "settings":
            result["diagnostics"] = self.diagnostics()
        return result

    def _safe_workspaces(self):
        try:
            return self.workspaces()
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return None

    def _registry_attempt_states(self):
        if not (self.root / ".git").exists():
            return {}
        try:
            registry = registry_for(self.root)
            if not registry:
                return {}
            states = {}
            for event in registry.events():
                payload = event.get("payload") or {}
                attempt_id = payload.get("attempt_id")
                if not attempt_id:
                    continue
                entry = states.setdefault(attempt_id, {"branch": event.get("branch") or ""})
                kind = event.get("event_type")
                if kind == "attempt.started":
                    entry["branch"] = event.get("branch") or entry["branch"]
                    entry["goal"] = payload.get("goal") or entry.get("goal")
                    entry["state"] = "active"
                elif kind == "attempt.state_changed":
                    entry["state"] = payload.get("state", entry.get("state"))
                    if payload.get("archive_branch"):
                        entry["archive_branch"] = payload["archive_branch"]
                elif kind == "attempt.archived":
                    entry["archive_branch"] = payload.get("archive_branch") or "archived"
            return states
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return {}

    def _workspace_hard_issues(self, monitor):
        hard_issues = []
        for item in monitor.get("sync_failures") or []:
            reasons = [str(v) for v in (item.get("error"), item.get("reason")) if v]
            hard_issues.append({
                "kind": "sync_failure",
                "title": item.get("path") or "sync_failure",
                "reasons": reasons or ["sync_failed"],
                "target": "workspaces",
            })
        for wf in monitor.get("workflows") or []:
            if wf.get("status") == "archived":
                continue
            issues = list(wf.get("issues") or [])
            current_status = wf.get("current_status")
            if current_status in {"blocked", "paused"} or issues:
                hard_issues.append({
                    "kind": "workspace",
                    "title": wf.get("topic") or wf.get("branch") or wf.get("workflow_id") or "",
                    "reasons": issues if issues else [str(current_status)],
                    "target": "workspaces",
                })
        return hard_issues

    def _recorded_validated_attempts(self, overview):
        attempt_ids = set()
        branches = set()
        for event in overview.get("events") or []:
            if event.get("event_type") != "exploration.recorded":
                continue
            payload = event.get("payload") or {}
            if payload.get("result") != "validated":
                continue
            if payload.get("attempt_id"):
                attempt_ids.add(payload["attempt_id"])
            branch = payload.get("branch") or event.get("branch")
            if branch:
                branches.add(branch)
        if hasattr(self.model, "recorded_validated_attempts"):
            try:
                model_ids, model_branches = self.model.recorded_validated_attempts()
                attempt_ids.update(model_ids)
                branches.update(model_branches)
            except (OSError, RuntimeError, ValueError):
                pass
        return attempt_ids, branches

    def _pending_decisions(self, overview, workflows, monitor_active):
        context = overview.get("context") or {}
        archived_branches = {wf.get("branch") for wf in workflows if wf.get("status") == "archived" and wf.get("branch")}
        archived_ids = {wf.get("workflow_id") for wf in workflows if wf.get("status") == "archived" and wf.get("workflow_id")}
        recorded_ids, recorded_branches = self._recorded_validated_attempts(overview)
        branch_exists_cache = {}

        def branch_exists(name):
            if not name:
                return False
            if name not in branch_exists_cache:
                branch_exists_cache[name] = (
                    _branch_ref_exists(primary_root(self.root), name)
                    if (self.root / ".git").exists()
                    else False
                )
            return branch_exists_cache[name]

        pending = []
        seen_branches = set()
        attempts = overview.get("attempts") if overview.get("attempts") is not None else (context.get("attempts") or [])
        for attempt in attempts or []:
            if attempt.get("state") != "validated":
                continue
            branch = str(attempt.get("branch") or "")
            attempt_id = attempt.get("attempt_id")
            if (attempt.get("archive_branch") or branch.startswith("archive/")
                    or branch in archived_branches or (attempt_id and attempt_id in archived_ids)):
                continue
            if ((attempt_id and attempt_id in recorded_ids) or (branch and branch in recorded_branches)) and not branch_exists(branch):
                continue
            if branch:
                seen_branches.add(branch)
            pending.append({
                "kind": "merge_candidate",
                "title": attempt.get("goal") or attempt.get("topic") or branch or str(attempt_id or ""),
                "branch": branch,
                "target": "workspaces",
            })

        attempt_states = self._registry_attempt_states() if monitor_active else {}
        for wf in workflows:
            if wf.get("status") != "open" or wf.get("track") == "stable":
                continue
            branch = str(wf.get("branch") or "")
            if not branch or branch.startswith("archive/") or branch in seen_branches:
                continue
            wf_id = wf.get("workflow_id") or ""
            if (wf_id in recorded_ids or branch in recorded_branches) and not branch_exists(branch):
                continue
            reg_attempt = attempt_states.get(wf_id)
            is_validated = (
                bool(reg_attempt and reg_attempt.get("state") == "validated" and not reg_attempt.get("archive_branch"))
                or wf.get("state") == "validated"
                or wf.get("verdict") == "validated"
            )
            if not is_validated:
                continue
            seen_branches.add(branch)
            pending.append({
                "kind": "merge_candidate",
                "title": (reg_attempt or {}).get("goal") or wf.get("goal") or wf.get("topic") or branch,
                "branch": branch,
                "target": "workspaces",
            })
        return pending

    def _overview_signals(self, overview):
        """Build fast overview hard-issue and pending-decision signals without git log scans."""
        context = overview.get("context") or {}
        hard_issues = []
        monitor = self._safe_workspaces()
        monitor_active = bool(monitor and monitor.get("enabled") is not False)
        workflows = (monitor.get("workflows") or []) if monitor_active else []
        if monitor_active:
            hard_issues.extend(self._workspace_hard_issues(monitor))
            managed_wfs = [wf for wf in workflows if wf.get("managed", True) and wf.get("status") != "external"]
            external_wfs = list(monitor.get("external_worktrees") or [
                wf for wf in workflows if wf.get("status") == "external" or wf.get("managed") is False
            ])
            open_wfs = [wf for wf in managed_wfs if wf.get("status") != "archived"]
            overview["workspace_summary"] = {
                "managed_count": len(managed_wfs),
                "external_count": len(external_wfs),
                "open_count": len(open_wfs),
                "active_task_count": sum(
                    1 for wf in open_wfs
                    if wf.get("current_status") in {"starting", "active", "finishing", "paused", "blocked"}
                ),
                "blocked_count": sum(
                    1 for wf in open_wfs
                    if wf.get("current_status") in {"blocked", "paused"} or wf.get("issues")
                ),
                "stale_count": sum(
                    1 for wf in managed_wfs
                    if wf.get("stale_worktree_dir")
                ),
            }
        else:
            active_task = overview.get("active_task") or context.get("active_task")
            is_blocked = bool(active_task and (active_task.get("status") in {"blocked", "paused"} or active_task.get("lifecycle_phase") in {"blocked", "paused"}))
            overview["workspace_summary"] = {
                "managed_count": 1,
                "external_count": 0,
                "open_count": 1,
                "active_task_count": 1 if active_task else 0,
                "blocked_count": 1 if is_blocked else 0,
                "stale_count": 0,
            }
        return {
            "hard_issues": hard_issues,
            "pending_decisions": self._pending_decisions(overview, workflows, monitor_active),
        }

    def _workspace_changes(self, workspace: Path, base_commit: str | None = None) -> list[dict]:
        """Read live modified/added/deleted/untracked paths using read-only Git commands."""
        changes: list[dict] = []
        seen: set[str] = set()
        if base_commit:
            diff = git.run(
                workspace,
                ["diff", "--name-status", "-z", "--no-renames", base_commit, "--"],
                check=False,
            )
            if diff.returncode == 0 and diff.stdout:
                fields = diff.stdout.rstrip("\0").split("\0")
                for kind, rel in zip(fields[::2], fields[1::2]):
                    if not rel or rel == "maintenance/events.jsonl":
                        continue
                    changes.append({"kind": kind, "path": rel})
                    seen.add(rel)
            untracked = git.run(
                workspace,
                ["ls-files", "--others", "--exclude-standard", "-z"],
                check=False,
            )
            if untracked.returncode == 0 and untracked.stdout:
                for rel in untracked.stdout.split("\0"):
                    if rel and rel not in seen:
                        changes.append({"kind": "?", "path": rel})
                        seen.add(rel)
            return changes
        status = git.run(workspace, ["status", "--porcelain", "-z", "--untracked-files=normal"], check=False)
        if status.returncode == 0 and status.stdout:
            for entry in status.stdout.split("\0"):
                if len(entry) < 4:
                    continue
                code = entry[:2].strip() or "?"
                rel = entry[3:]
                if rel and rel != "maintenance/events.jsonl" and rel not in seen:
                    changes.append({"kind": code, "path": rel})
                    seen.add(rel)
        return changes

    def _workspace_history(self, workflow: dict, registry_tasks_by_wf: dict, registry_events_by_branch: dict, *, limit: int = 10) -> list[dict]:
        """Build read-only recent task history for one workspace without touching SQLite."""
        wf_id = workflow["workflow_id"]
        branch = workflow.get("archive_branch") or workflow["branch"]
        origin_branch = workflow["branch"]
        events: dict[str, dict] = {}
        try:
            for event in branch_events(self.root, workflow):
                events[event["event_id"]] = event
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass
        for b in {origin_branch, branch}:
            for event in registry_events_by_branch.get(b, []):
                events.setdefault(event["event_id"], event)
        by_task: dict[str, list[dict]] = {}
        for event in sorted(events.values(), key=lambda item: item["occurred_at"]):
            if event.get("branch") not in {origin_branch, branch} or not event.get("task_id"):
                continue
            by_task.setdefault(event["task_id"], []).append(event)
        rows_by_id = registry_tasks_by_wf.get(wf_id, {})
        history = []
        for task_id in list(dict.fromkeys([*by_task, *rows_by_id])):
            history.append(history_entry(task_id, rows_by_id.get(task_id), by_task.get(task_id, [])))
        history.sort(key=lambda task: (task.get("started_at") or "", task.get("task_id") or ""), reverse=True)
        return history[:limit]

    def workspaces(self, *, force: bool = False):
        rev = self._workspaces_revision()
        if not force and self._workspaces_cache is not None and rev == self.workspaces_revision:
            return dict(self._workspaces_cache)
        monitor = project_snapshot(self.root, known_primary=True)
        if not monitor["enabled"]:
            overview = self._building_overview if self._building_overview is not None else self.load("overview")
            context = overview["context"]
            active = context["active_task"]
            main = monitor["workflows"][0]
            main["branch"] = context["branch"]
            main["current_task"] = {**active, "status": active["lifecycle_phase"],
                                    "updated_at": active["started_at"]} if active else None
        registry_tasks_by_wf: dict[str, dict] = {}
        registry_events_by_branch: dict[str, list[dict]] = {}
        if monitor["enabled"] and (self.root / ".git").exists():
            try:
                registry = registry_for(self.root)
                if registry:
                    for task in registry.tasks():
                        wf_key = task.get("workflow_id") or ("main" if task.get("branch") == "main" else task.get("branch"))
                        if wf_key:
                            registry_tasks_by_wf.setdefault(wf_key, {})[task["task_id"]] = task
                    for event in registry.events():
                        registry_events_by_branch.setdefault(event.get("branch"), []).append(event)
            except (OSError, RuntimeError, ValueError):
                pass
        physical = {Path(tree["path"]): tree for tree in monitor["worktrees"]}
        summaries = []
        for item in monitor["workflows"]:
            managed = bool(item.get("managed", True))
            stale_dir = bool(item.get("stale_worktree_dir", False))
            stale_path = item.get("stale_worktree_path")
            remediation_command = item.get("remediation_command")
            raw_path = item.get("path")
            path = Path(raw_path) if raw_path else None
            open_path = None
            if stale_path and Path(stale_path).is_dir():
                open_path = stale_path
            elif path and path.is_dir():
                open_path = str(path)

            if not managed or item.get("status") == "external":
                summaries.append({
                    "workflow_id": item["workflow_id"],
                    "topic": item.get("topic"),
                    "track": None,
                    "branch": item.get("branch") or "",
                    "path": raw_path,
                    "open_path": open_path,
                    "managed": False,
                    "status": "external",
                    "current_status": None,
                    "task_id": None,
                    "current_step": None,
                    "has_completed": False,
                    "lifecycle_step": None,
                    "dirty": None,
                    "issues": [],
                    "updated_at": None,
                    "stale_worktree_dir": False,
                    "stale_worktree_path": None,
                    "remediation_command": None,
                    "changes": [],
                    "history": [],
                })
                continue

            active = item.get("current_task")
            last = active or item.get("last_task") or {}
            branch = item.get("archive_branch") or item["branch"]
            archived = item["status"] == "archived"
            if (
                not archived
                and item["workflow_id"] != "main"
                and item["status"] == "open"
                and path is None
                and active is None
                and not _branch_ref_exists(self.root, branch)
            ):
                archived = True
            status = "archived" if archived else item["status"]
            issues = [] if archived else list(last.get("issues", []))
            dirty = None if archived else last.get("dirty")
            changes: list[dict] = []
            if not archived and path:
                tree = physical.get(path)
                if monitor["enabled"] and tree is None:
                    issues.append("路径失效" if not path.is_dir() else "Git 已移除或工作树已移动")
                elif path.is_dir():
                    changes = self._workspace_changes(path, item.get("base_commit"))
                    if dirty is None:
                        dirty = bool(changes)
                    if not last.get("workspace") and not changes:
                        status_check = git.run(path, ["status", "--porcelain", "-z", "--untracked-files=normal"], check=False)
                        if status_check.returncode:
                            issues.append("无法读取工作区状态")
                        else:
                            dirty = bool(status_check.stdout)
            history = self._workspace_history(item, registry_tasks_by_wf, registry_events_by_branch, limit=10)
            current_step = (
                None if archived else (
                    (active or {}).get("current_step")
                    or ((active or {}).get("checkpoint") or {}).get("current_step")
                    or last.get("current_step")
                    or None
                )
            )
            has_completed = False if archived else bool(last and last.get("status") == "completed")
            step = None if archived else _workflow_lifecycle_step(active, dirty, issues)
            summaries.append({
                "workflow_id": item["workflow_id"],
                "topic": item.get("topic"),
                "track": item["track"],
                "branch": branch,
                "path": raw_path,
                "open_path": open_path,
                "managed": True,
                "status": status,
                "current_status": active["status"] if active else None,
                "task_id": active["task_id"] if active else None,
                "current_step": current_step,
                "has_completed": has_completed,
                "lifecycle_step": step,
                "dirty": dirty,
                "issues": issues,
                "updated_at": last.get("updated_at"),
                "stale_worktree_dir": stale_dir,
                "stale_worktree_path": stale_path,
                "remediation_command": remediation_command,
                "changes": changes,
                "history": history,
            })
        result = {
            **{key: monitor.get(key) for key in ("enabled", "unified", "pending_events", "sync_failures")},
            "workflows": summaries,
            "external_worktrees": list(monitor.get("external_worktrees") or []),
        }
        self._workspaces_cache = result
        self.workspaces_revision = rev
        return dict(result)
