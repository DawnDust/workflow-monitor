"""Pure workflow state token calculation."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _token_material(state: dict[str, Any]) -> dict[str, Any]:
    active = state.get("active_task") or {}
    sidecar = state.get("sidecar") or {}
    git = state.get("git") or {}
    return {
        "project_version": state.get("project_version"),
        "application_version": state.get("application_version"),
        "branch": state.get("branch"),
        "head": git.get("head"),
        "relation": git.get("relation"),
        "worktree": state.get("worktree_signature"),
        "journal_hash": state.get("journal_hash"),
        "task_id": active.get("task_id"),
        "task_branch": active.get("branch"),
        "state_updated": active.get("state_updated"),
        "phase": sidecar.get("phase"),
        "last_completed": (state.get("last_completed") or {}).get("task_id"),
    }


def state_token(state: dict[str, Any]) -> str:
    material = json.dumps(
        _token_material(state), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]
