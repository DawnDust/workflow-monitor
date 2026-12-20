"""Shared read-only projections for CLI output and the desktop dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Callable

from ... import __version__
from ...core.catalog import decode_item
from ..config_paths import read_project_config
from ..git import client as git_client
from ..system.finish_preflight import assemble_finish_preflight
from ..system.resource_layout import (
    catalog_consistency_issues, catalog_health_summary, catalog_ignore_rules,
    is_legacy_program_resource, resource_for_path,
)
from ..system.folder_index import folder_index
from .database import open_readonly
from .store import (
    SCHEMA_VERSION, ensure_database_with_status, journal_hash, rows, canonical_json,
    schema_layout_is_current,
)
from ..system.verification import changed_paths_from_baseline
from .project_registry import registry_for


DB_REBUILD_COMMAND = "workflow-monitor db rebuild"


class ReadModelError(RuntimeError):
    pass


GIT_RELATION_LABELS = {
    "synced": "同步",
    "ahead": "领先",
    "behind": "落后",
    "diverged": "分叉",
    "local": "本地",
    "unavailable": "不可用",
}

AUXILIARY_TASK_RE = re.compile(
    r"^\d{8}_(?:publish_.+|record_.+_publication)_\d+$",
    re.IGNORECASE,
)


def git_state_summary(state: dict) -> str:
    branch = state.get("branch") or "未知分支"
    head = state.get("head") or "未知"
    if state.get("relation") == "local":
        return f"本地 {branch}：{head}\n关系：本地"
    upstream_ref = state.get("upstream_ref") or "origin/main"
    upstream_head = state.get("upstream_head") or "不可用"
    relation = GIT_RELATION_LABELS.get(state.get("relation"), state.get("relation") or "不可用")
    return f"本地 {branch}：{head}\n{upstream_ref}：{upstream_head}\n关系：{relation}"


def compact_text(value: object, fallback: str = "未设置") -> str:
    text = " ".join(str(value or "").split())
    return text or fallback


def git_state_inline(state: dict) -> str:
    branch = state.get("branch") or "未知分支"
    head = str(state.get("head") or "未知")
    local = head[:8] if head not in {"未知", "不可用"} else head
    if state.get("relation") == "local":
        return f"{branch} {local}：本地"
    upstream_ref = state.get("upstream_ref") or "origin/main"
    upstream_head = str(state.get("upstream_head") or "不可用")
    relation = GIT_RELATION_LABELS.get(state.get("relation"), state.get("relation") or "不可用")
    upstream = upstream_head[:8] if upstream_head not in {"未知", "不可用"} else upstream_head
    return f"{branch} {local} 与 {upstream_ref} {upstream}：{relation}"


def action_overview_text(context: dict) -> str:
    state = context.get("overview_state") or context.get("state") or {}
    active = context.get("active_task")
    active_text = (
        f"{active.get('task_id')}（{active.get('branch') or context.get('branch') or '未知分支'}）"
        if active else "无"
    )
    separator = "─" * 32
    lines = [
        "项目概览",
        f"当前分支：{compact_text(context.get('branch'))}",
        f"当前目标：{compact_text(state.get('goal'))}",
        separator,
        "",
        "当前执行",
        f"状态：{compact_text(state.get('status'))}",
        f"活动任务：{active_text}",
        f"当前判决：{compact_text(state.get('judgment'))}",
        f"工作断点：{compact_text(state.get('breakpoint'))}",
        f"当前阻塞：{compact_text(state.get('blocker'), '无。')}",
        "下一步：",
    ]
    steps = state.get("next_steps") or []
    lines.extend(f"{index}. {compact_text(item)}" for index, item in enumerate(steps, 1))
    if not steps:
        lines.append("无。")
    lines.extend([
        f"Git 同步：{git_state_inline(context.get('git_state') or {})}",
    ])
    handoffs = context.get("recent_handoffs") or []
    if handoffs:
        latest = handoffs[0]
        lines.append(
            "最近完成："
            f"{compact_text(latest.get('occurred_at'), '未知时间')}｜"
            f"{compact_text(latest.get('task'), '未知任务')}｜"
            f"{compact_text(latest.get('result'), '未知结果')}"
        )
    else:
        lines.append("最近完成：无。")
    lines.extend([separator, "", "探索概览"])
    attempts = context.get("active_attempts") or []
    if attempts:
        for attempt in attempts:
            lines.append(
                f"- {attempt.get('branch')}｜{compact_text(attempt.get('current_step'))}｜"
                f"{compact_text(attempt.get('next_step'))}｜{attempt.get('updated_at') or '未知时间'}"
            )
    else:
        lines.append("- 无 active 探索。")
    lines.append(separator)
    return "\n".join(lines) + "\n"


def is_auxiliary_task_id(task_id: str | None) -> bool:
    return bool(task_id and AUXILIARY_TASK_RE.fullmatch(task_id))


def is_publication_step(value: object) -> bool:
    text = str(value or "").strip().casefold()
    if not text:
        return False
    if any(token in text for token in ("推送", "远端哈希", "origin/")):
        return True
    if re.search(r"\b(?:commit|push)\b", text):
        return True
    artifact_tokens = ("已验证", "改动", "代码", "文件", "版本", "变更")
    if "提交" in text and any(token in text for token in artifact_tokens):
        return True
    return "发布" in text and any(token in text for token in (*artifact_tokens, "全部"))


class MaintenanceReadModel:
    def __init__(self, database: Path, journal: Path, branch_provider: Callable[[], str], repo: Path | None = None):
        self.database_path = database
        self.journal_path = journal
        self.branch_provider = branch_provider
        self.repo_path = repo or journal.parent.parent

    def _git(self, *arguments: str) -> str:
        completed = git_client.run(self.repo_path, list(arguments), check=False)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise ReadModelError(f"读取 Git 发布状态失败: {detail or '未知 Git 错误'}")
        return completed.stdout

    @staticmethod
    def _is_missing_upstream_error(detail: str) -> bool:
        lowered = detail.lower()
        return (
            "needed a single revision" in lowered
            or "no upstream configured" in lowered
            or "unknown revision" in lowered
        )

    def git_state(self, default_branch: str = "main", *, branch: str | None = None) -> dict:
        branch = branch or self.branch_provider()
        upstream_ref = f"origin/{default_branch}"
        result = {
            "branch": branch,
            "head": None,
            "upstream_ref": upstream_ref,
            "upstream_head": None,
            "relation": "unavailable",
            "ahead": None,
            "behind": None,
            "error": None,
        }
        try:
            result["head"] = self._git("rev-parse", "--verify", "HEAD").strip()
            try:
                result["upstream_head"] = self._git(
                    "rev-parse", "--verify", f"refs/remotes/{upstream_ref}",
                ).strip()
            except ReadModelError as exc:
                if self._is_missing_upstream_error(str(exc)):
                    result["upstream_ref"] = None
                    result["relation"] = "local"
                    result["error"] = None
                    return result
                raise
            counts = self._git(
                "rev-list", "--left-right", "--count", f"HEAD...refs/remotes/{upstream_ref}",
            ).strip().split()
            if len(counts) != 2:
                raise ReadModelError("Git 未返回可识别的领先/落后计数")
            ahead, behind = (int(value) for value in counts)
            result["ahead"], result["behind"] = ahead, behind
            if ahead == 0 and behind == 0:
                result["relation"] = "synced"
            elif ahead > 0 and behind == 0:
                result["relation"] = "ahead"
            elif ahead == 0 and behind > 0:
                result["relation"] = "behind"
            else:
                result["relation"] = "diverged"
        except (ReadModelError, ValueError) as exc:
            result["error"] = str(exc)
        return result

    def _event_commit_map(self) -> dict[str, list[str]]:
        output = self._git(
            "log", "--all", "--reverse", "--format=@@PROJECT_HOOKS_COMMIT:%H",
            "--patch", "--unified=0", "--no-color", "--no-ext-diff", "--",
            self.journal_path.relative_to(self.repo_path).as_posix(),
        )
        current: str | None = None
        result: dict[str, list[str]] = {}
        for line in output.splitlines():
            if line.startswith("@@PROJECT_HOOKS_COMMIT:"):
                current = line.split(":", 1)[1].strip()
                continue
            if current is None or not line.startswith("+{"):
                continue
            try:
                event_id = json.loads(line[1:]).get("event_id")
            except json.JSONDecodeError:
                continue
            if event_id and current not in result.setdefault(event_id, []):
                result[event_id].append(current)
        return result

    def _publication_projection(self, connection: sqlite3.Connection) -> dict:
        default = "main"
        publication_ref = f"origin/{default}"
        event_commits = self._event_commit_map()
        event_tasks = {
            row["event_id"]: row["task_id"]
            for row in rows(connection, "SELECT event_id, task_id FROM events WHERE task_id IS NOT NULL")
        }
        by_hash: dict[str, dict] = {}
        for event_id, hashes in event_commits.items():
            task_id = event_tasks.get(event_id)
            if not task_id:
                continue
            for commit_hash in hashes:
                commit = by_hash.setdefault(commit_hash, {
                    "hash": commit_hash, "task_ids": [], "event_ids": [],
                    "parents": [], "published": None,
                })
                if task_id not in commit["task_ids"]:
                    commit["task_ids"].append(task_id)
                if event_id not in commit["event_ids"]:
                    commit["event_ids"].append(event_id)
        available = True
        try:
            published = set(self._git("rev-list", f"refs/remotes/{publication_ref}").splitlines())
        except ReadModelError:
            available = False
            published = set()
        for commit in by_hash.values():
            commit["published"] = commit["hash"] in published if available else None
        return {
            "publication": {"ref": publication_ref, "available": available},
            "commits": list(by_hash.values()),
        }

    def _branch_attempts(self) -> list[dict]:
        try:
            output = self._git(
                "for-each-ref", "--format=%(refname)",
                "refs/heads/research", "refs/heads/experiment", "refs/heads/sandbox",
                "refs/heads/archive", "refs/remotes/origin/research",
                "refs/remotes/origin/experiment", "refs/remotes/origin/sandbox",
                "refs/remotes/origin/archive",
            )
        except ReadModelError:
            return []
        refs: dict[str, str] = {}
        for ref in output.splitlines():
            if ref.startswith("refs/heads/"):
                branch = ref.removeprefix("refs/heads/")
                refs[branch] = ref
            elif ref.startswith("refs/remotes/origin/"):
                branch = ref.removeprefix("refs/remotes/origin/")
                refs.setdefault(branch, ref)
        attempts_by_branch: dict[str, dict] = {}
        journal_relative = self.journal_path.relative_to(self.repo_path).as_posix()
        for ref in refs.values():
            try:
                text = self._git("show", f"{ref}:{journal_relative}")
            except ReadModelError:
                continue
            events = []
            for raw in text.splitlines():
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
            events.sort(key=lambda item: (item.get("occurred_at", ""), item.get("event_id", "")))
            attempts_in_ref: dict[tuple[str, str], dict] = {}
            for event in events:
                payload = event.get("payload") or {}
                kind = event.get("event_type")
                if kind == "attempt.started":
                    attempt_id = payload.get("attempt_id")
                    if not attempt_id:
                        continue
                    attempt_key = (str(event.get("branch") or ""), str(attempt_id))
                    attempts_in_ref[attempt_key] = {
                        "exploration_id": event.get("branch"),
                        "attempt_id": attempt_id, "branch": event.get("branch"),
                        "track": payload.get("track"), "topic": payload.get("topic"),
                        "base_commit": payload.get("base_commit"), "goal": payload.get("goal"),
                        "acceptance": payload.get("acceptance", []),
                        "hypothesis": None, "conclusion": None, "current_step": None,
                        "progress": None, "next_step": None, "state": "active", "pr": None,
                        "archive_branch": None, "evidence": [],
                        "created_at": event.get("occurred_at"), "updated_at": event.get("occurred_at"),
                    }
                    continue
                attempt_id = payload.get("attempt_id")
                attempt = attempts_in_ref.get((str(event.get("branch") or ""), str(attempt_id)))
                if not attempt:
                    continue
                if kind == "attempt.updated":
                    for key in ("hypothesis", "conclusion", "current_step", "progress", "next_step"):
                        if payload.get(key) is not None:
                            attempt[key] = payload[key]
                    for evidence in payload.get("evidence", []):
                        if evidence not in attempt["evidence"]:
                            attempt["evidence"].append(evidence)
                elif kind == "attempt.state_changed":
                    attempt["state"] = payload.get("state", attempt["state"])
                    attempt["pr"] = payload.get("pr") or attempt["pr"]
                    attempt["archive_branch"] = payload.get("archive_branch") or attempt["archive_branch"]
                elif kind == "attempt.archived":
                    attempt["archive_branch"] = payload.get("archive_branch")
                attempt["updated_at"] = event.get("occurred_at") or attempt["updated_at"]
            for attempt in attempts_in_ref.values():
                branch = str(attempt.get("branch") or "")
                current = attempts_by_branch.get(branch)
                if current is None or attempt.get("updated_at", "") > current.get("updated_at", ""):
                    attempts_by_branch[branch] = attempt
        return list(attempts_by_branch.values())

    def attempts_across_branches(self) -> list[dict]:
        return self._branch_attempts()

    def _open(self, *, check_integrity: bool = True) -> tuple[sqlite3.Connection, bool, str, str]:
        try:
            return ensure_database_with_status(
                self.database_path, self.journal_path, check_integrity=check_integrity,
            )
        except (OSError, sqlite3.DatabaseError, RuntimeError) as exc:
            raise ReadModelError(str(exc)) from exc

    def _open_readonly(self, *, check_integrity: bool = False) -> tuple[sqlite3.Connection | None, dict]:
        """Open the SQLite projection strictly read-only without ever rebuilding or writing."""
        try:
            expected_hash = journal_hash(self.journal_path)
        except OSError:
            expected_hash = ""
        if not self.database_path.is_file():
            return None, {
                "db_needs_rebuild": True,
                "db_reason": "missing",
                "remediation_command": DB_REBUILD_COMMAND,
                "integrity": "missing",
                "journal_hash": expected_hash,
                "fatal": True,
            }
        connection = None
        try:
            connection = open_readonly(self.database_path, timeout=2.0)
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION or not schema_layout_is_current(connection):
                connection.close()
                return None, {
                    "db_needs_rebuild": True,
                    "db_reason": "outdated_schema",
                    "remediation_command": DB_REBUILD_COMMAND,
                    "integrity": "outdated",
                    "journal_hash": expected_hash,
                    "fatal": True,
                }
            integrity = "ok"
            if check_integrity:
                row = connection.execute("PRAGMA quick_check").fetchone()
                integrity = str(row[0]) if row else "error"
                if integrity != "ok":
                    connection.close()
                    return None, {
                        "db_needs_rebuild": True,
                        "db_reason": "integrity_failed",
                        "remediation_command": DB_REBUILD_COMMAND,
                        "integrity": integrity,
                        "journal_hash": expected_hash,
                        "fatal": True,
                    }
            stored = connection.execute("SELECT value FROM meta WHERE key='journal_hash'").fetchone()
            journal_matches = bool(stored and expected_hash and stored[0] == expected_hash)
            if not journal_matches and expected_hash:
                return connection, {
                    "db_needs_rebuild": True,
                    "db_reason": "journal_mismatch",
                    "remediation_command": DB_REBUILD_COMMAND,
                    "integrity": integrity,
                    "journal_hash": expected_hash,
                    "fatal": False,
                }
            return connection, {
                "db_needs_rebuild": False,
                "db_reason": None,
                "remediation_command": None,
                "integrity": integrity,
                "journal_hash": expected_hash,
                "fatal": False,
            }
        except (OSError, sqlite3.DatabaseError):
            if connection is not None:
                connection.close()
            return None, {
                "db_needs_rebuild": True,
                "db_reason": "unreadable",
                "remediation_command": DB_REBUILD_COMMAND,
                "integrity": "error",
                "journal_hash": expected_hash,
                "fatal": True,
            }

    def _effective_config(self) -> dict:
        try:
            loaded = read_project_config(self.repo_path)
            return loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            return {}

    def _catalog_health_payload(
        self, catalog_items: list[dict], folders: list[dict] | None = None, *, config: dict | None = None,
    ) -> dict:
        cfg = config if config is not None else self._effective_config()
        summary = catalog_health_summary(self.repo_path, catalog_items, folders, config=cfg)
        by_path = {
            str(item.get("path")).casefold(): item
            for item in catalog_items
            if item.get("path") and item.get("status") != "archived"
        }
        unregistered_commands = []
        fix_commands = []
        for rel in summary["unregistered_files"]:
            res = resource_for_path(rel)
            kind = res.kind if res is not None else "other"
            title = Path(rel).stem
            cmd = f'workflow-monitor catalog add --path "{rel}" --kind {kind} --title "{title}"'
            unregistered_commands.append({"path": rel, "kind": kind, "command": cmd})
            fix_commands.append({"kind": "unindexed", "path": rel, "item_id": None, "command": cmd})
        missing_commands = []
        for rel in summary["missing_files"]:
            item = by_path.get(rel.casefold()) or {}
            item_id = item.get("item_id")
            ack_cmd = (
                f'workflow-monitor catalog acknowledge-missing {item_id} --reason "..."'
                if item_id else None
            )
            reconcile_cmd = "workflow-monitor catalog reconcile"
            missing_commands.append({
                "path": rel,
                "item_id": item_id,
                "ack_command": ack_cmd,
                "reconcile_command": reconcile_cmd,
            })
            if ack_cmd:
                fix_commands.append({"kind": "missing", "path": rel, "item_id": item_id, "command": ack_cmd})
        if summary["missing_files"]:
            fix_commands.append({"kind": "reconcile", "path": None, "item_id": None, "command": "workflow-monitor catalog reconcile"})
        return {
            **summary,
            "unregistered_commands": unregistered_commands,
            "missing_commands": missing_commands,
            "reconcile_command": "workflow-monitor catalog reconcile",
            "fix_commands": fix_commands,
        }

    @staticmethod
    def _elapsed_seconds(started_at: str | None) -> int | None:
        if not started_at:
            return None
        text = str(started_at).strip()
        if "（" in text:
            text = text.split("（", 1)[0].strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
        return max(0, int(delta))

    @classmethod
    def _active_task_summary(cls, active_data: dict | None, projection: dict | None = None) -> dict | None:
        if not active_data:
            return None
        status = active_data.get("lifecycle_phase") or "active"
        changed_paths = list(active_data.get("changed_paths") or [])
        blocker = str((projection or {}).get("blocker") or active_data.get("blocker") or "")
        remediation = (
            ["workflow-monitor task resume", "workflow-monitor end --compact"]
            if status in {"paused", "blocked"}
            else []
        )
        return {
            "task_id": active_data.get("task_id"),
            "branch": active_data.get("branch"),
            "track": active_data.get("track"),
            "scope": active_data.get("scope"),
            "status": status,
            "lifecycle_phase": status,
            "started_at": active_data.get("started_at"),
            "elapsed_seconds": cls._elapsed_seconds(active_data.get("started_at")),
            "changed_paths_count": len(changed_paths),
            "changed_paths": changed_paths,
            "current_step": (projection or {}).get("current_step"),
            "blocker": blocker,
            "remediation_commands": remediation,
        }

    @staticmethod
    def _recent_tasks(connection: sqlite3.Connection, *, limit: int = 12) -> list[dict]:
        archive_rows = rows(
            connection,
            "SELECT event_id, occurred_at, task_id, branch, summary, result, payload_json "
            "FROM task_archive ORDER BY occurred_at DESC, event_id DESC LIMIT ?",
            (max(limit * 3, 40),),
        )
        seen_tasks: set[str] = set()
        recent: list[dict] = []
        for item in archive_rows:
            task_id = item.get("task_id")
            if is_auxiliary_task_id(task_id):
                continue
            dedupe_key = str(task_id or item.get("event_id"))
            if dedupe_key in seen_tasks:
                continue
            seen_tasks.add(dedupe_key)
            try:
                payload = json.loads(item.get("payload_json") or "{}")
            except (TypeError, ValueError):
                payload = {}
            recent.append({
                "task_id": task_id,
                "time": item.get("occurred_at"),
                "branch": item.get("branch"),
                "kind": payload.get("kind") or payload.get("track") or "task",
                "result": item.get("result"),
                "summary": item.get("summary") or payload.get("note") or "",
            })
            if len(recent) >= limit:
                break
        return recent

    def _db_needs_rebuild_payload(self, branch: str, *, view: str, status_info: dict, config: dict | None = None) -> dict:
        cfg = config if config is not None else self._effective_config()
        dir_globs, extensions = catalog_ignore_rules(cfg)
        health = {
            "status": "needs_rebuild",
            "db_needs_rebuild": True,
            "db_reason": status_info["db_reason"],
            "remediation_command": status_info["remediation_command"],
            "resource_issues": [],
            "schema_version": SCHEMA_VERSION,
            "events": 0,
            "journal_hash": status_info["journal_hash"],
            "rebuilt": False,
        }
        empty_catalog_health = {
            "all_registered": True,
            "registered_count": 0,
            "unregistered_files": [],
            "missing_files": [],
            "acknowledged_missing_count": 0,
            "warnings": [],
            "hard_issues": [],
            "issues": [],
            "unregistered_commands": [],
            "missing_commands": [],
            "reconcile_command": "workflow-monitor catalog reconcile",
            "fix_commands": [],
        }
        base = {
            "branch": branch,
            "health": health,
            "db_needs_rebuild": True,
            "db_reason": status_info["db_reason"],
            "remediation_command": status_info["remediation_command"],
        }
        if view == "overview":
            return {
                **base,
                "context": {
                    "branch": branch,
                    "state": None,
                    "overview_state": None,
                    "field_sources": {},
                    "contract": {
                        "application_version": __version__,
                        "schema_version": SCHEMA_VERSION,
                        "core_read_order": cfg.get("core_read_order", ["maintenance/CORE.md"]),
                    },
                    "recent_handoffs": [],
                    "active_task": None,
                },
                "attempt": None,
                "attempts": [],
                "catalog_items": [],
                "catalog_health": empty_catalog_health,
                "active_task": None,
                "recent_tasks": [],
            }
        if view == "resources":
            return {
                **base,
                "catalog_items": [],
                "catalog_folders": [],
                "resource_directories": [],
                "resource_index": {"folders": [], "entries": {}},
                "catalog_health": empty_catalog_health,
                "unregistered_files": [],
                "missing_files": [],
                "ignore_dir_globs": list(dir_globs),
                "ignore_extensions": list(extensions),
            }
        return {
            **base,
            "context": {"field_sources": {}},
            "events": [],
            "events_count": 0,
            "ignore_dir_globs": list(dir_globs),
            "ignore_extensions": list(extensions),
        }

    def _connection(self) -> tuple[sqlite3.Connection, bool]:
        connection, rebuilt, _, _ = self._open(check_integrity=True)
        return connection, rebuilt

    def recorded_validated_attempts(self) -> tuple[set[str], set[str]]:
        connection, status_info = self._open_readonly(check_integrity=False)
        if connection is None:
            return set(), set()
        try:
            attempt_ids: set[str] = set()
            branches: set[str] = set()
            for row in connection.execute(
                "SELECT attempt_id, branch, archive_branch FROM attempts WHERE state='validated'"
            ).fetchall():
                if row["attempt_id"]:
                    attempt_ids.add(row["attempt_id"])
                if row["branch"]:
                    branches.add(row["branch"])
                if row["archive_branch"]:
                    branches.add(row["archive_branch"])
            for row in connection.execute(
                "SELECT branch, payload_json FROM events WHERE event_type='exploration.recorded'"
            ).fetchall():
                payload = json.loads(row["payload_json"])
                if payload.get("result") != "validated":
                    continue
                if payload.get("attempt_id"):
                    attempt_ids.add(payload["attempt_id"])
                branch = payload.get("branch") or row["branch"]
                if branch:
                    branches.add(branch)
            return attempt_ids, branches
        except sqlite3.DatabaseError:
            return set(), set()
        finally:
            connection.close()

    @staticmethod
    def _decode_attempt(connection: sqlite3.Connection, row: sqlite3.Row) -> dict:
        result = dict(row)
        result["exploration_id"] = result["branch"]
        result["acceptance"] = json.loads(result.pop("acceptance_json"))
        result["evidence"] = [item["evidence"] for item in rows(
            connection,
            "SELECT evidence FROM attempt_evidence WHERE attempt_id=? ORDER BY occurred_at, event_id",
            (result["attempt_id"],),
        )]
        return result

    @classmethod
    def _attempt(cls, connection: sqlite3.Connection, branch: str) -> dict | None:
        row = connection.execute("SELECT * FROM attempts WHERE branch=? OR archive_branch=? LIMIT 1", (branch, branch)).fetchone()
        return cls._decode_attempt(connection, row) if row is not None else None

    @classmethod
    def _attempts(cls, connection: sqlite3.Connection) -> list[dict]:
        attempt_rows = connection.execute(
            "SELECT * FROM attempts ORDER BY created_at DESC, attempt_id"
        ).fetchall()
        return [cls._decode_attempt(connection, row) for row in attempt_rows]

    def _context(
        self,
        connection: sqlite3.Connection,
        branch: str,
        *,
        overview: bool = False,
        include_branch_attempts: bool = True,
    ) -> dict:
        handoff_branch = branch
        archive_rows = rows(
            connection,
            "SELECT event_id, occurred_at, task_id, summary, result, payload_json "
            "FROM task_archive WHERE branch=? ORDER BY occurred_at DESC, event_id DESC LIMIT 20",
            (handoff_branch,),
        )
        if not archive_rows and branch != "main":
            handoff_branch = "main"
            archive_rows = rows(
                connection,
                "SELECT event_id, occurred_at, task_id, summary, result, payload_json "
                "FROM task_archive WHERE branch='main' ORDER BY occurred_at DESC, event_id DESC LIMIT 20",
            )
        handoff_by_task: dict[str, dict] = {}
        for item in archive_rows:
            if is_auxiliary_task_id(item.get("task_id")):
                continue
            payload = json.loads(item["payload_json"])
            key = item.get("task_id") or f"archive:{item['occurred_at']}:{item['summary']}"
            handoff_by_task[key] = {
                "event_id": item["event_id"],
                "occurred_at": item["occurred_at"],
                "task_id": item.get("task_id"),
                "task": item["summary"],
                "result": payload.get("note") or item["result"],
                "main_goal_change": payload.get("main_goal") or "unchanged",
            }
        handoffs = sorted(
            handoff_by_task.values(),
            key=lambda item: (item["occurred_at"], item["event_id"]),
            reverse=True,
        )[:5]
        for item in handoffs:
            item.pop("event_id", None)
        active = connection.execute("SELECT * FROM active_tasks ORDER BY started_at DESC LIMIT 1").fetchone()
        registry = registry_for(self.repo_path) if (self.repo_path / ".git").exists() else None
        registered = registry.active(self.repo_path) if registry else None
        if registry:
            state = json.loads(registered["state_json"]) if registered else {}
            active = {"task_id": registered["task_id"], "started_at": registered["started_at"], "branch": registered["branch"], "record_json": canonical_json(state["record"]), "state_updated": state.get("checkpoint_recorded", False)} if registered and state.get("record") else None
        active_data = None
        active_record = None
        if active:
            active_record = json.loads(active["record_json"])
            active_data = {
                "task_id": active["task_id"],
                "started_at": active["started_at"],
                "branch": active["branch"],
                "state_updated": bool(active["state_updated"]),
                "checkpoint_recorded": bool(active["state_updated"]),
                "scope": active_record.get("declaration", {}).get("scope"),
                "acceptance": active_record.get("declaration", {}).get("acceptance", []),
                "track": active_record.get("git", {}).get("track"),
                "lifecycle_phase": registered["status"] if registered else "active",
                "changed_paths": [] if overview else changed_paths_from_baseline(
                    self.database_path.parent.parent, active_record.get("baseline", {}),
                ),
            }
        attempts = []
        for row in connection.execute(
            "SELECT * FROM attempts ORDER BY updated_at DESC, branch"
        ).fetchall():
            item = dict(row)
            item["exploration_id"] = item["branch"]
            item["acceptance"] = json.loads(item.pop("acceptance_json"))
            item["evidence"] = [evidence["evidence"] for evidence in rows(
                connection,
                "SELECT evidence FROM attempt_evidence WHERE attempt_id=? ORDER BY occurred_at, event_id",
                (item["attempt_id"],),
            )]
            attempts.append(item)
        by_branch = {item["branch"]: item for item in attempts}
        for item in ([] if (overview or not include_branch_attempts) else self._branch_attempts()):
            current = by_branch.get(item["branch"])
            if current is None or item.get("updated_at", "") > current.get("updated_at", ""):
                by_branch[item["branch"]] = item
        attempts = sorted(
            by_branch.values(), key=lambda item: (item.get("updated_at", ""), item["branch"]),
            reverse=True,
        )
        root = self.database_path.parent.parent
        checkpoint = None
        checkpoint_sources: dict = {}
        if active:
            checkpoint = connection.execute(
                "SELECT * FROM task_checkpoints WHERE task_id=?", (active["task_id"],),
            ).fetchone()
        checkpoint_data = dict(checkpoint) if checkpoint else {}
        if checkpoint_data:
            checkpoint_data["next_actions"] = json.loads(checkpoint_data.pop("next_actions_json"))
            checkpoint_data["changed_paths"] = json.loads(checkpoint_data.pop("changed_paths_json"))
            checkpoint_sources = json.loads(checkpoint_data.pop("field_sources_json"))
        active_attempt = next((item for item in attempts if item["state"] == "active" and item["branch"] == branch), None)
        latest_archive = connection.execute(
            "SELECT * FROM task_archive WHERE branch=? ORDER BY occurred_at DESC, event_id DESC LIMIT 1",
            (branch,),
        ).fetchone()
        latest_payload = json.loads(latest_archive["payload_json"]) if latest_archive else {}
        if not checkpoint_data and latest_archive:
            recent_checkpoint = connection.execute(
                "SELECT * FROM task_checkpoints WHERE task_id=?", (latest_archive["task_id"],),
            ).fetchone()
            if recent_checkpoint:
                checkpoint_data = dict(recent_checkpoint)
                checkpoint_data["next_actions"] = json.loads(checkpoint_data.pop("next_actions_json"))
                checkpoint_data["changed_paths"] = json.loads(checkpoint_data.pop("changed_paths_json"))
                checkpoint_sources = json.loads(checkpoint_data.pop("field_sources_json"))

        def event_source(event_type: str, *, task_id: str | None = None) -> dict:
            clauses, params = ["event_type=?"], [event_type]
            if task_id:
                clauses.append("task_id=?")
                params.append(task_id)
            row = connection.execute(
                "SELECT event_id, task_id FROM events WHERE " + " AND ".join(clauses)
                + " ORDER BY occurred_at DESC, event_id DESC LIMIT 1", params,
            ).fetchone()
            return {
                "event_type": event_type,
                "event_id": row["event_id"] if row else None,
                "task_id": row["task_id"] if row else task_id,
            }

        start_source = event_source("task.started", task_id=active["task_id"]) if active else None
        attempt_task_id = (
            active["task_id"] if active else
            (latest_archive["task_id"] if latest_archive else None)
        )
        attempt_source = event_source("attempt.updated", task_id=attempt_task_id) if active_attempt else None
        if active_attempt and (not attempt_source or not attempt_source.get("event_id")):
            attempt_source = event_source("attempt.started", task_id=active_attempt.get("attempt_id"))
        recent_source = {
            "event_type": "task.finished", "event_id": latest_archive["event_id"],
            "task_id": latest_archive["task_id"],
        } if latest_archive else None

        projection: dict = {}
        field_sources: dict = {}

        def choose(field: str, candidates: list[tuple[object, dict | None]]) -> None:
            for value, source in candidates:
                if value not in (None, "", []) or (value is not None and source and source.get("event_type") == "task.checkpointed" and source.get("event_id")):
                    projection[field] = value
                    field_sources[field] = source
                    return

        declaration = (active_record or {}).get("declaration", {})
        choose("goal", [
            (declaration.get("scope"), start_source),
            ((active_attempt or {}).get("goal"), attempt_source),
            (latest_archive["summary"] if latest_archive else None, recent_source),
        ])
        choose("current_step", [
            (checkpoint_data.get("current_step"), checkpoint_sources.get("current_step")),
            ((active_attempt or {}).get("current_step"), attempt_source),
        ])
        choose("judgment", [
            (checkpoint_data.get("judgment"), checkpoint_sources.get("judgment")),
            ((active_attempt or {}).get("progress") or (active_attempt or {}).get("conclusion"), attempt_source),
            (latest_payload.get("note"), recent_source),
        ])
        choose("breakpoint", [
            (checkpoint_data.get("breakpoint"), checkpoint_sources.get("breakpoint")),
            ((active_attempt or {}).get("current_step"), attempt_source),
            (latest_payload.get("note"), recent_source),
        ])
        choose("next_steps", [
            (checkpoint_data.get("next_actions"), checkpoint_sources.get("next_actions")),
            ([active_attempt.get("next_step")] if active_attempt and active_attempt.get("next_step") else None, attempt_source),
        ])
        choose("blocker", [
            (checkpoint_data.get("blocker"), checkpoint_sources.get("blocker")),
        ])
        projection["status"] = projection.get("current_step") or "未设置"
        field_sources["status"] = field_sources.get("current_step")
        projection["task_id"] = (
            active["task_id"] if active else
            checkpoint_data.get("task_id") or
            (latest_archive["task_id"] if latest_archive else None)
        )
        projection["branch"] = branch
        preflight = None
        verification = None
        checkpoint_status = "missing"
        if active and active_record and not overview:
            task_events = []
            for event in connection.execute(
                """SELECT event_id, occurred_at, event_type, branch, task_id, payload_json
                   FROM events WHERE task_id=? ORDER BY occurred_at, rowid""",
                (active["task_id"],),
            ).fetchall():
                item = dict(event)
                item["payload"] = json.loads(item.pop("payload_json"))
                task_events.append(item)
            preflight = assemble_finish_preflight(
                root,
                active_record,
                task_events,
                changed_paths=active_data["changed_paths"],
            )
            verification = preflight["verification"]
            checkpoint_status = preflight["checkpoint_status"]
        if active_data:
            active_data["checkpoint_status"] = checkpoint_status
            if overview and not active_data.get("changed_paths") and checkpoint_data.get("changed_paths"):
                active_data["changed_paths"] = list(checkpoint_data.get("changed_paths") or [])
            if checkpoint_data.get("blocker"):
                active_data["blocker"] = checkpoint_data.get("blocker")
        try:
            config = read_project_config(root)
        except (OSError, ValueError):
            config = {}
        return {
            "branch": branch,
            "state": projection or None,
            "overview_state": projection or None,
            "field_sources": field_sources,
            "contract": {
                "application_version": __version__, "schema_version": SCHEMA_VERSION,
                "core_read_order": config.get("core_read_order", ["maintenance/CORE.md"]),
            },
            "verification": verification,
            "finish_preflight": preflight,
            "checkpoint_status": checkpoint_status if active else "not-applicable",
            "required_actions": (preflight or {}).get("required_actions", []),
            "git_state": {} if overview else self.git_state(branch=branch),
            "recent_handoffs": handoffs,
            "active_task": active_data,
            "attempts": attempts,
            "active_attempts": [item for item in attempts if item["state"] == "active"],
        }

    def context(
        self,
        branch: str | None = None,
        *,
        include_publication: bool = True,
        include_branch_attempts: bool = True,
    ) -> dict:
        branch = branch or self.branch_provider()
        connection, _ = self._connection()
        try:
            context = self._context(
                connection, branch, include_branch_attempts=include_branch_attempts,
            )
            task_details = {}
            if include_publication:
                try:
                    publication = self._publication_projection(connection)
                    task_details = self._task_details(connection, publication)
                except (OSError, ReadModelError, subprocess.SubprocessError):
                    task_details = {}
            context = self._apply_overview_state(context, task_details)
            return context
        finally:
            connection.close()

    def attempt(self, branch: str | None = None) -> dict | None:
        branch = branch or self.branch_provider()
        connection, _ = self._connection()
        try:
            return self._attempt(connection, branch)
        finally:
            connection.close()

    @staticmethod
    def _exploration_rows(connection: sqlite3.Connection, limit: int | None = None) -> list[dict]:
        attempt_rows = rows(
            connection,
            "SELECT attempt_id, branch, goal, state, archive_branch, updated_at "
            "FROM attempts ORDER BY updated_at DESC, attempt_id DESC",
        )
        values: list[dict] = []
        for item in attempt_rows:
            evidence = "; ".join(
                row["evidence"] for row in rows(
                    connection,
                    "SELECT evidence FROM attempt_evidence WHERE attempt_id=? ORDER BY occurred_at, event_id",
                    (item["attempt_id"],),
                )
            )
            event_row = connection.execute(
                "SELECT event_id, task_id FROM events WHERE branch=? AND event_type LIKE 'attempt.%' "
                "ORDER BY occurred_at DESC, event_id DESC LIMIT 1",
                (item["branch"],),
            ).fetchone()
            values.append({
                "event_id": event_row["event_id"] if event_row else item["attempt_id"],
                "branch": item["branch"],
                "occurred_at": item["updated_at"],
                "goal": item["goal"],
                "result": item["state"],
                "evidence": evidence,
                "disposition_ref": item["archive_branch"] or item["branch"],
                "task_id": event_row["task_id"] if event_row else None,
                "exploration_id": item["branch"],
            })
        return values if limit is None else values[:limit]

    def records(self, kind: str, limit: int = 20) -> list[dict]:
        connection, _ = self._connection()
        try:
            if kind == "history":
                return rows(connection, "SELECT event_id, occurred_at, task_id, summary, evidence, result, branch, payload_json FROM task_archive ORDER BY occurred_at DESC, event_id DESC LIMIT ?", (limit,))
            if kind == "explorations":
                return self._exploration_rows(connection, limit)
            if kind == "events":
                values = rows(connection, "SELECT event_id, occurred_at, event_type, branch, task_id, payload_json FROM events ORDER BY occurred_at DESC, event_id DESC LIMIT ?", (limit,))
                for value in values:
                    value["payload"] = json.loads(value.pop("payload_json"))
                return values
            raise ReadModelError(f"未知查询类型: {kind}")
        finally:
            connection.close()

    def _exploration_integration_status(self, branch: str, event_id: str, *, reader=None) -> str:
        source_ref = None
        for candidate in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
            if reader is not None:
                if candidate in reader.refs:
                    source_ref = candidate
                    break
                continue
            result = git_client.run(
                self.repo_path, ["show-ref", "--verify", "--quiet", candidate], check=False,
            )
            if result.returncode == 0:
                source_ref = candidate
                break
        if source_ref is None:
            return "merge_unknown"

        statuses = []
        for base_ref in ("refs/heads/main", "refs/remotes/origin/main"):
            if reader is not None:
                if base_ref not in reader.refs:
                    continue
            else:
                available = git_client.run(
                    self.repo_path, ["show-ref", "--verify", "--quiet", base_ref], check=False,
                )
                if available.returncode != 0:
                    continue
            try:
                journal_relative = self.journal_path.resolve().relative_to(self.repo_path.resolve()).as_posix()
                resolve = reader.evidence if reader else lambda base, source, **kwargs: git_client.integration_evidence(self.repo_path, base, source, **kwargs)
                evidence = resolve(
                    base_ref, source_ref,
                    required_path=journal_relative, required_text=event_id,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            statuses.append(evidence["state"])
        if "merged" in statuses:
            return "merged"
        if "pending_merge" in statuses:
            return "pending_merge"
        return "merge_unknown"

    def _search_index(self, connection: sqlite3.Connection, *, integration_statuses=None, integration_reader=None) -> list[dict]:
        result: list[dict] = []
        integration_statuses = {} if integration_statuses is None else integration_statuses
        integrated_archive_event_ids: set[str] = set()
        for row in connection.execute(
            "SELECT event_id, payload_json FROM events WHERE event_type='attempt.archived'",
        ).fetchall():
            payload = json.loads(row["payload_json"])
            if payload.get("disposition") == "validated-integrated" and payload.get("integrated_commit"):
                integrated_archive_event_ids.add(row["event_id"])
        archive_status_labels = {
            "archived": "已归档", "unarchived": "未归档", "unknown": "归档状态未知",
            "not_applicable": "不适用",
        }
        merge_status_labels = {
            "merged": "已合并", "pending_merge": "待合并", "merge_unknown": "合并状态未知",
            "not_applicable": "不适用",
        }

        def add(kind: str, label: str, target: str, record_id: str, occurred_at: str,
                branch: str, title: str, summary: str, values: list[object],
                task_ids: list[str] | None = None, status: str = "未标注",
                status_code: str = "unspecified", archive_status_code: str = "not_applicable",
                merge_status_code: str = "not_applicable") -> None:
            search_text = " ".join(str(value or "") for value in values)
            result.append({
                "kind": kind,
                "kind_label": label,
                "target": target,
                "record_id": record_id,
                "occurred_at": occurred_at,
                "branch": branch,
                "title": title,
                "summary": summary,
                "status": status,
                "status_code": status_code,
                "archive_status": archive_status_labels.get(archive_status_code, archive_status_labels["unknown"]),
                "archive_status_code": archive_status_code,
                "merge_status": merge_status_labels.get(merge_status_code, merge_status_labels["not_applicable"]),
                "merge_status_code": merge_status_code,
                "search_text": search_text,
                "task_ids": task_ids or [],
            })

        task_rows = rows(connection, "SELECT event_id, occurred_at, task_id, summary, evidence, result, branch FROM task_archive")
        for item in task_rows:
            add("task", "任务", "history", item["event_id"], item["occurred_at"], item["branch"],
                item["summary"] or item["task_id"] or "未命名任务", item["result"] or "",
                [item["task_id"], item["summary"], item["evidence"], item["result"], item["branch"]],
                [item["task_id"]] if item["task_id"] else [])

        exploration_rows = self._exploration_rows(connection)
        for item in exploration_rows:
            archived = (
                str(item.get("branch") or "").startswith("archive/")
                or str(item.get("disposition_ref") or "").startswith("archive/")
            )
            branch = str(item.get("branch") or "")
            integration_status = "not_applicable"
            if item["result"] == "validated":
                key = (branch, item["event_id"])
                if item["event_id"] in integrated_archive_event_ids:
                    integration_status = "merged"
                elif key in integration_statuses:
                    integration_status = integration_statuses[key]
                else:
                    integration_status = self._exploration_integration_status(branch, item["event_id"], reader=integration_reader)
                    if integration_status in {"merged", "pending_merge"}:
                        integration_statuses[key] = integration_status
            if item["result"] == "abandoned":
                disposition_status = "已遗弃"
            elif archived:
                disposition_status = "已归档"
            elif item["result"] == "validated" and (
                item["event_id"] in integrated_archive_event_ids or integration_status == "merged"
            ):
                disposition_status = "已合并"
            elif item["result"] == "validated" and integration_status == "pending_merge":
                disposition_status = "待合并"
            elif item["result"] == "validated":
                disposition_status = "合并状态未知"
            elif item["result"] == "active":
                disposition_status = "进行中"
            elif item["result"] in {"negative", "inconclusive", "paused"}:
                disposition_status = "待归档"
            else:
                disposition_status = "未处置"
            merge_status_code = (
                "merged" if item["result"] == "validated" and item["event_id"] in integrated_archive_event_ids
                else integration_status if item["result"] == "validated" else "not_applicable"
            )
            add("exploration", "探索", "explorations", item["event_id"], item["occurred_at"], item["branch"],
                item["goal"] or item["branch"], item["result"] or "",
                [item["branch"], item["goal"], item["result"], item["evidence"], item["disposition_ref"],
                 item["task_id"], disposition_status],
                [item["task_id"]] if item["task_id"] else [], disposition_status,
                {"已遗弃": "abandoned", "已归档": "archived", "已合并": "merged",
                 "合并状态未知": "merge_unknown", "待合并": "pending_merge", "进行中": "active",
                 "待归档": "pending_archive", "未处置": "undisposed"}[disposition_status],
                "archived" if archived else (
                    "unarchived" if item.get("branch") or item.get("disposition_ref") else "unknown"
                ),
                merge_status_code,
            )

        for raw in rows(connection, "SELECT * FROM catalog_items"):
            item = decode_item(raw)
            if (item.get("status") != "archived"
                    and is_legacy_program_resource(item.get("path") or "")):
                continue
            add(
                "catalog", item["kind_label"], "catalog", item["item_id"],
                item["updated_at"], item["branch"], item["title"], item["summary"],
                [
                    item["item_id"], item["kind"], item["kind_label"], item["title"],
                    item["summary"], item.get("path"), item["status"], item["tags"],
                    item["source"], item["metadata"], item["branch"], item.get("task_id"),
                ],
                [item["task_id"]] if item.get("task_id") else [],
                {"active": "有效", "missing": "文件缺失", "archived": "已归档"}.get(item["status"], "未标注"),
                {"active": "catalog_active", "missing": "catalog_missing", "archived": "archived"}.get(item["status"], "unspecified"),
                "archived" if item.get("status") == "archived" else (
                    "unarchived" if item.get("status") in {"active", "missing"} else "unknown"
                ),
            )

        return sorted(
            result,
            key=lambda item: (item["occurred_at"][:19].replace(" ", "T"), item["record_id"]),
            reverse=True,
        )

    @staticmethod
    def _task_details(connection: sqlite3.Connection, publication: dict) -> dict[str, dict]:
        event_rows = rows(
            connection,
            "SELECT event_id, occurred_at, event_type, branch, task_id, payload_json FROM events "
            "WHERE task_id IS NOT NULL ORDER BY occurred_at, event_id",
        )
        events_by_task: dict[str, list[dict]] = {}
        for event in event_rows:
            if event["event_type"] == "decision.recorded" or event["event_type"].startswith("workbench."):
                continue
            event["payload"] = json.loads(event.pop("payload_json"))
            events_by_task.setdefault(event["task_id"], []).append(event)

        archives = {
            item["task_id"]: item for item in rows(
                connection,
                "SELECT event_id, occurred_at, task_id, summary, evidence, result, branch, payload_json "
                "FROM task_archive WHERE task_id IS NOT NULL",
            )
        }
        explorations = [
            item for item in MaintenanceReadModel._exploration_rows(connection)
            if item.get("task_id") is not None
        ]
        explorations_by_task: dict[str, list[dict]] = {}
        commits_by_task: dict[str, list[dict]] = {}
        for item in explorations:
            explorations_by_task.setdefault(item["task_id"], []).append(item)
        for commit in publication.get("commits", []):
            for task_id in commit.get("task_ids", []):
                commits_by_task.setdefault(task_id, []).append(commit)

        task_ids = set(events_by_task) | set(archives) | set(explorations_by_task) | set(commits_by_task)
        details: dict[str, dict] = {}
        for task_id in task_ids:
            task_events = events_by_task.get(task_id, [])
            archive = archives.get(task_id)
            start = next((item for item in task_events if item["event_type"] == "task.started"), None)
            finish = next((item for item in reversed(task_events) if item["event_type"] in {"task.finished", "task.receipt_imported"}), None)
            attempt_start = next((item for item in task_events if item["event_type"] == "attempt.started"), None)
            finish_payload = finish["payload"] if finish else {}
            start_payload = start["payload"] if start else {}
            attempt_payload = attempt_start["payload"] if attempt_start else {}

            evidence: list[str] = []
            if archive and archive.get("evidence"):
                evidence.append(archive["evidence"])
            conclusion = finish_payload.get("note") or ""
            for event in task_events:
                payload = event["payload"]
                values = payload.get("evidence", [])
                if isinstance(values, str):
                    values = [values]
                for value in values:
                    if value and value not in evidence:
                        evidence.append(value)
                if payload.get("conclusion"):
                    conclusion = payload["conclusion"]

            related: list[dict] = []
            for item in explorations_by_task.get(task_id, []):
                related.append({
                    "kind": "exploration", "kind_label": "探索", "occurred_at": item["occurred_at"],
                    "title": item["goal"], "summary": item["result"], "target": "explorations",
                    "record_id": item["event_id"], "task_id": task_id,
                })
            for event in task_events:
                payload = event["payload"]
                summary = next((payload.get(key) for key in ("summary", "scope", "goal", "state", "task") if payload.get(key)), "")
                related.append({
                    "kind": "event", "kind_label": "事件", "occurred_at": event["occurred_at"],
                    "title": event["event_type"], "summary": str(summary), "target": "events",
                    "record_id": event["event_id"], "task_id": task_id,
                })
            related.sort(key=lambda item: (item["occurred_at"], item["record_id"]), reverse=True)

            branch = (archive or {}).get("branch") or (task_events[0]["branch"] if task_events else "")
            started_at = start["occurred_at"] if start else finish_payload.get("started_at") or (task_events[0]["occurred_at"] if task_events else "")
            finished_at = (archive or {}).get("occurred_at") or (finish["occurred_at"] if finish else "")
            result = (archive or {}).get("result") or "active"
            task_commits = commits_by_task.get(task_id, [])
            linked_commits = [commit["hash"] for commit in task_commits]
            published_commits = [commit["hash"] for commit in task_commits if commit.get("published")]
            publication_available = publication.get("publication", {}).get("available", False)
            if not finish:
                publication_status = "进行中"
            elif not linked_commits:
                publication_status = "仅记录"
            elif not publication_available:
                publication_status = "未知"
            elif len(published_commits) == len(linked_commits):
                publication_status = "已发布"
            elif published_commits:
                publication_status = "部分发布"
            else:
                publication_status = "待发布"
            details[task_id] = {
                "task_id": task_id,
                "goal": start_payload.get("scope") or (archive or {}).get("summary") or attempt_payload.get("goal") or "",
                "acceptance": start_payload.get("acceptance") or attempt_payload.get("acceptance") or "",
                "started_at": started_at,
                "finished_at": finished_at,
                "branch": branch,
                "result": result,
                "status": publication_status,
                "publication_status": publication_status,
                "is_auxiliary": is_auxiliary_task_id(task_id),
                "parent_task_id": None,
                "auxiliary_tasks": [],
                "conclusion": conclusion,
                "evidence": evidence,
                "related": related,
            }
        return details

    @staticmethod
    def _apply_overview_state(context: dict, task_details: dict[str, dict]) -> dict:
        state = context.get("state")
        if not state:
            context["overview_state"] = None
            context["visible_next_steps"] = []
            context["completed_next_steps"] = []
            context["publication_completed"] = False
            return context
        overview = dict(state)
        recorded_steps = list(state.get("next_steps", []))
        git_state = context.get("git_state") or {}
        source = task_details.get(state.get("task_id") or "", {})
        parent_task_id = source.get("parent_task_id")
        primary = task_details.get(parent_task_id, source) if parent_task_id else source
        task_is_published = primary.get("publication_status") == "已发布"
        if git_state.get("relation") == "synced" and task_is_published:
            completed_steps = [
                step for step in recorded_steps if is_publication_step(step)
            ]
        else:
            completed_steps = []
        visible_steps = [
            step for step in recorded_steps if step not in completed_steps
        ]
        publication_completed = bool(
            not context.get("active_task")
            and context.get("branch") == "main"
            and git_state.get("relation") == "synced"
            and task_is_published
        )
        overview["next_steps"] = visible_steps
        if publication_completed:
            task_name = primary.get("goal") or state.get("goal") or "已验证改动"
            conclusion = primary.get("conclusion") or "任务已完成"
            upstream_ref = git_state.get("upstream_ref") or "origin/main"
            upstream_head = git_state.get("upstream_head") or ""
            overview["status"] = "已完成并发布"
            overview["judgment"] = f"{task_name}已发布到 {upstream_ref}"
            overview["breakpoint"] = (
                f"{conclusion}；发布提交 {upstream_head[:8]}"
                if upstream_head else conclusion
            )
            overview["task_id"] = primary.get("task_id") or state.get("task_id")
        context["overview_state"] = overview
        context["visible_next_steps"] = visible_steps
        context["completed_next_steps"] = completed_steps
        context["publication_completed"] = publication_completed
        return context

    def dashboard_overview(self, branch: str | None = None) -> dict:
        """Project direction, catalog health, and recent tasks strictly read-only."""
        branch = branch or self.branch_provider()
        cfg = self._effective_config()
        connection, status_info = self._open_readonly(check_integrity=False)
        if connection is None:
            return self._db_needs_rebuild_payload(branch, view="overview", status_info=status_info, config=cfg)
        try:
            context = self._context(connection, branch, overview=True)
            catalog = [decode_item(item) for item in rows(connection, "SELECT * FROM catalog_items")]
            folders = rows(connection, "SELECT * FROM catalog_folders ORDER BY path, folder_id")
            catalog_health = self._catalog_health_payload(catalog, folders, config=cfg)
            resource_issues = catalog_health["issues"]
            attempts = context.pop("attempts", [])
            projection = context.get("overview_state") or context.get("state") or {}
            active_task = self._active_task_summary(context.get("active_task"), projection)
            recent_tasks = self._recent_tasks(connection, limit=12)
            for key in ("active_attempts", "state"):
                context.pop(key, None)
            needs_rebuild = bool(status_info["db_needs_rebuild"])
            integrity = status_info["integrity"]
            health_status = (
                "needs_rebuild" if needs_rebuild
                else ("attention" if (catalog_health["hard_issues"] or not catalog_health["all_registered"]) else "passed")
                if integrity == "ok" else integrity
            )
            return {
                "branch": branch,
                "context": context,
                "attempt": self._attempt(connection, branch),
                "attempts": attempts,
                "catalog_items": catalog,
                "catalog_health": catalog_health,
                "active_task": active_task,
                "recent_tasks": recent_tasks,
                "db_needs_rebuild": needs_rebuild,
                "db_reason": status_info["db_reason"],
                "remediation_command": status_info["remediation_command"],
                "health": {
                    "status": health_status,
                    "db_needs_rebuild": needs_rebuild,
                    "db_reason": status_info["db_reason"],
                    "remediation_command": status_info["remediation_command"],
                    "resource_issues": resource_issues,
                    "schema_version": SCHEMA_VERSION,
                    "events": connection.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                    "journal_hash": status_info["journal_hash"],
                    "rebuilt": False,
                },
            }
        except sqlite3.DatabaseError:
            return self._db_needs_rebuild_payload(
                branch,
                view="overview",
                status_info={**status_info, "db_needs_rebuild": True, "db_reason": "unreadable",
                             "remediation_command": DB_REBUILD_COMMAND, "integrity": "error"},
                config=cfg,
            )
        finally:
            connection.close()

    def dashboard_snapshot(self, branch: str | None = None, *, limit: int = 1000, view: str | None = "all") -> dict:
        branch = branch or self.branch_provider()
        effective_view = view or "all"
        cfg = self._effective_config()
        dir_globs, extensions = catalog_ignore_rules(cfg)
        if effective_view in {"settings", "resources", "overview"}:
            connection, status_info = self._open_readonly(check_integrity=False)
            if connection is None:
                return self._db_needs_rebuild_payload(branch, view=effective_view, status_info=status_info, config=cfg)
            rebuilt = False
            integrity = status_info["integrity"]
            current_journal_hash = status_info["journal_hash"]
            needs_rebuild = bool(status_info["db_needs_rebuild"])
            db_reason = status_info["db_reason"]
            remediation_command = status_info["remediation_command"]
        else:
            connection, rebuilt, integrity, current_journal_hash = self._open(check_integrity=True)
            needs_rebuild = False
            db_reason = None
            remediation_command = None
        try:
            if effective_view == "settings":
                context = self._context(connection, branch, overview=True)
                events_count = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                health = {
                    "status": "needs_rebuild" if needs_rebuild else ("passed" if integrity == "ok" else integrity),
                    "db_needs_rebuild": needs_rebuild,
                    "db_reason": db_reason,
                    "remediation_command": remediation_command,
                    "resource_issues": [],
                    "schema_version": SCHEMA_VERSION,
                    "events": events_count,
                    "journal_hash": current_journal_hash,
                    "rebuilt": False,
                }
                return {
                    "branch": branch,
                    "health": health,
                    "context": {"field_sources": context.get("field_sources") or {}},
                    "events": [],
                    "events_count": events_count,
                    "ignore_dir_globs": list(dir_globs),
                    "ignore_extensions": list(extensions),
                    "db_needs_rebuild": needs_rebuild,
                    "db_reason": db_reason,
                    "remediation_command": remediation_command,
                }
            catalog_items = [
                decode_item(item) for item in rows(
                    connection,
                    "SELECT * FROM catalog_items ORDER BY updated_at DESC, item_id",
                )
            ]
            folders = rows(connection, "SELECT * FROM catalog_folders ORDER BY path, folder_id")
            resource_index = folder_index(self.repo_path, catalog_items, folders, config=cfg)
            catalog_health = self._catalog_health_payload(catalog_items, folders, config=cfg)
            resource_issues = catalog_health["issues"]
            health_status = (
                "needs_rebuild" if needs_rebuild
                else ("attention" if (catalog_health["hard_issues"] or not catalog_health["all_registered"]) else "passed")
                if integrity == "ok" else integrity
            )
            health = {
                "status": health_status,
                "db_needs_rebuild": needs_rebuild,
                "db_reason": db_reason,
                "remediation_command": remediation_command,
                "resource_issues": resource_issues,
                "schema_version": SCHEMA_VERSION,
                "events": connection.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "journal_hash": current_journal_hash,
                "rebuilt": rebuilt,
            }
            if effective_view == "resources":
                return {
                    "branch": branch,
                    "health": health,
                    "catalog_items": catalog_items,
                    "catalog_folders": folders,
                    "resource_directories": [folder for folder in resource_index["folders"] if folder["path"] != "resources"],
                    "resource_index": resource_index,
                    "catalog_health": catalog_health,
                    "unregistered_files": catalog_health["unregistered_files"],
                    "missing_files": catalog_health["missing_files"],
                    "ignore_dir_globs": list(dir_globs),
                    "ignore_extensions": list(extensions),
                    "db_needs_rebuild": needs_rebuild,
                    "db_reason": db_reason,
                    "remediation_command": remediation_command,
                }
            context = self._context(connection, branch)
            history = rows(connection, "SELECT event_id, occurred_at, task_id, summary, evidence, result, branch, payload_json FROM task_archive ORDER BY occurred_at DESC, event_id DESC LIMIT ?", (limit,)) if effective_view == "all" else []
            explorations = self._exploration_rows(connection, limit) if effective_view == "all" else []
            events = rows(connection, "SELECT event_id, occurred_at, event_type, branch, task_id, payload_json FROM events ORDER BY occurred_at DESC, event_id DESC LIMIT ?", (limit,)) if effective_view == "all" else []
            events = [event for event in events if not (
                event["event_type"] == "decision.recorded" or event["event_type"].startswith("workbench.")
            )]
            for event in events:
                event["payload"] = json.loads(event.pop("payload_json"))
            task_details = {}
            if effective_view in {"all", "overview"}:
                try:
                    publication = self._publication_projection(connection)
                except (OSError, ReadModelError, subprocess.SubprocessError):
                    publication = {"publication": {"ref": "origin/main", "available": False}, "commits": []}
                task_details = self._task_details(connection, publication)
            context = self._apply_overview_state(context, task_details)
            return {
                "branch": branch,
                "health": health,
                "context": context,
                "history": history,
                "explorations": explorations,
                "attempt": self._attempt(connection, branch),
                "attempts": self._attempts(connection),
                "events": events,
                "search_index": self._search_index(connection) if effective_view == "all" else [],
                "task_details": task_details,
                "catalog_items": catalog_items,
                "catalog_folders": folders,
                "resource_directories": [folder for folder in resource_index["folders"] if folder["path"] != "resources"],
                "resource_index": resource_index,
                "catalog_health": catalog_health,
            }
        except sqlite3.DatabaseError:
            if effective_view in {"settings", "resources", "overview"}:
                return self._db_needs_rebuild_payload(
                    branch,
                    view=effective_view,
                    status_info={"db_needs_rebuild": True, "db_reason": "unreadable",
                                 "remediation_command": DB_REBUILD_COMMAND, "integrity": "error",
                                 "journal_hash": current_journal_hash},
                    config=cfg,
                )
            raise
        finally:
            connection.close()
