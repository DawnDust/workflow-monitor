"""Read only the data used by the selected Dashboard page."""

from pathlib import Path
import subprocess

from ..config_paths import resolve_config_path
from ..git import client as git
from ..git.worktrees import repository_context
from ..persistence.project_registry import registry_for
from ..persistence.store import load_events
from .workflow_views import _branch_ref_exists, _main_journal_events, primary_root, project_snapshot


DASHBOARD_VIEWS = frozenset({"overview", "workflow", "workspaces", "search", "resources", "research-stages", "settings"})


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
    def __init__(self, root, model, search, diagnostics):
        self.root = root
        self.model = model
        self.search = search
        self.diagnostics = diagnostics
        self.overview_revision = None
        self.overview = None
        self._building_overview = None

    def revision(self):
        paths = [self.model.journal_path, resolve_config_path(self.root)]
        marker = self.root / ".git"
        if marker.exists():
            git_context = repository_context(self.root)
            registry = git_context.shared_dir / "registry.sqlite3"
            paths.extend((git_context.git_dir / "HEAD", registry, registry.with_name(registry.name + "-wal")))
        return tuple(file_revision(path) for path in paths)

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
        if view == "workflow":
            return {"branch": self.overview_branch()}
        if view == "workspaces":
            return {"branch": self.overview_branch(), "project_monitor": self.workspaces()}
        if view == "search":
            return self.search.load(force=force)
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

    def _integrity_signals(self, context):
        issues = []
        for review in context.get("reviews") or []:
            if "integrity_issue" not in (review.get("reason_codes") or []):
                continue
            reasons = list(review.get("issues") or review.get("reasons") or [])
            issues.append({
                "kind": "integrity",
                "title": review.get("title") or review.get("path") or review.get("object") or "",
                "reasons": reasons,
                "target": "resources",
                "object": review.get("object"),
            })
        return issues

    @staticmethod
    def _conflict_reasons(conflict):
        reasons = list(conflict.get("reasons") or [])
        if reasons:
            return reasons
        if conflict.get("kind"):
            reasons.append(str(conflict["kind"]))
        branches = [str(src["branch"]) for src in (conflict.get("sources") or []) if src.get("branch")]
        if branches:
            reasons.append(" · ".join(branches))
        return reasons or ["pending"]

    def _workspace_hard_issues(self, monitor):
        hard_issues = []
        for conflict in monitor.get("conflicts") or []:
            if conflict.get("status") != "pending":
                continue
            hard_issues.append({
                "kind": "conflict",
                "title": conflict.get("object") or conflict.get("title") or conflict.get("conflict_id") or "",
                "reasons": self._conflict_reasons(conflict),
                "target": "workspaces",
            })
        for item in monitor.get("migration_conflicts") or []:
            reasons = [str(v) for v in (item.get("reason"), item.get("error"), item.get("kind")) if v]
            title = (item.get("path") or " · ".join(item.get("paths") or [])
                     or item.get("task_id") or item.get("event_id") or item.get("kind") or "migration_conflict")
            hard_issues.append({
                "kind": "migration_conflict",
                "title": title,
                "reasons": list(dict.fromkeys(reasons)) or ["migration_conflict"],
                "target": "workspaces",
            })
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
        events = list(overview.get("events") or [])
        if (self.root / ".git").exists():
            try:
                events.extend(_main_journal_events(primary_root(self.root)))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
        elif getattr(self.model, "journal_path", None) and self.model.journal_path.is_file():
            try:
                events.extend(load_events(self.model.journal_path))
            except (OSError, RuntimeError, ValueError):
                pass
        attempt_ids = set()
        branches = set()
        for event in events:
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

        current_stage_id = (context.get("current_stage") or {}).get("stage_id")
        for stage in context.get("stages") or []:
            is_active = (
                stage.get("status") == "active"
                or bool(stage.get("is_current"))
                or (current_stage_id is not None and stage.get("stage_id") == current_stage_id
                    and stage.get("status") not in {"completed", "paused", "archived"})
            )
            if not is_active:
                continue
            for rev in reversed(stage.get("revisions") or []):
                if isinstance(rev, dict):
                    pending.append({
                        "kind": "revision",
                        "title": stage.get("title") or stage.get("stage_id") or "",
                        "revision": rev.get("revision") or "",
                        "summary": rev.get("summary") or "",
                        "occurred_at": rev.get("occurred_at") or "",
                        "target": "overview",
                    })
        return pending

    def _overview_signals(self, overview):
        """Build fast overview hard-issue and pending-decision signals without git log scans."""
        context = overview.get("context") or {}
        hard_issues = self._integrity_signals(context)
        monitor = self._safe_workspaces()
        monitor_active = bool(monitor and monitor.get("enabled") is not False)
        workflows = (monitor.get("workflows") or []) if monitor_active else []
        if monitor_active:
            hard_issues.extend(self._workspace_hard_issues(monitor))
            open_wfs = [wf for wf in workflows if wf.get("status") != "archived"]
            overview["workspace_summary"] = {
                "open_count": len(open_wfs),
                "active_task_count": sum(
                    1 for wf in open_wfs
                    if wf.get("current_status") in {"starting", "active", "finishing", "paused", "blocked"}
                ),
            }
        else:
            overview["workspace_summary"] = {
                "open_count": 1,
                "active_task_count": 1 if context.get("active_task") else 0,
            }
        return {
            "hard_issues": hard_issues,
            "pending_decisions": self._pending_decisions(overview, workflows, monitor_active),
        }

    def workspaces(self):
        monitor = project_snapshot(self.root, known_primary=True)
        if not monitor["enabled"]:
            overview = self._building_overview if self._building_overview is not None else self.load("overview")
            context = overview["context"]
            active = context["active_task"]
            main = monitor["workflows"][0]
            main["branch"] = context["branch"]
            main["current_task"] = {**active, "status": active["lifecycle_phase"],
                                    "updated_at": active["started_at"]} if active else None
        physical = {Path(tree["path"]): tree for tree in monitor["worktrees"]}
        summaries = []
        for item in monitor["workflows"]:
            active = item.get("current_task")
            last = active or item.get("last_task") or {}
            path = Path(item["path"]) if item.get("path") else None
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
            if not archived and path and not last.get("workspace"):
                tree = physical.get(path)
                if monitor["enabled"] and tree is None:
                    issues.append("路径失效" if not path.is_dir() else "Git 已移除或工作树已移动")
                else:
                    changes = git.run(path, ["status", "--porcelain", "-z", "--untracked-files=normal"], check=False)
                    if changes.returncode:
                        issues.append("无法读取工作区状态")
                    else:
                        dirty = bool(changes.stdout)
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
                "workflow_id": item["workflow_id"], "topic": item.get("topic"), "track": item["track"],
                "branch": branch, "path": item.get("path"),
                "status": status, "current_status": active["status"] if active else None,
                "task_id": active["task_id"] if active else None,
                "current_step": current_step,
                "has_completed": has_completed,
                "lifecycle_step": step,
                "dirty": dirty, "issues": issues, "updated_at": last.get("updated_at"),
            })
        return {**{key: monitor.get(key) for key in ("enabled", "unified", "pending_events", "conflicts",
                  "migration_conflicts", "sync_failures")}, "workflows": summaries}
