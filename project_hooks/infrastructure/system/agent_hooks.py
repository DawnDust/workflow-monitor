"""Antigravity lifecycle hook handler (SessionStart context injection)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable, TextIO


def find_hook_project(
    payload: dict,
    *,
    project_finder: Callable[[Path], Path | None],
    fallback_root: Path | None = None,
) -> Path | None:
    """Locate the Workflow Monitor project root from hook metadata."""
    candidates: list[Path] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(Path(cwd))
    workspace_paths = payload.get("workspacePaths")
    if workspace_paths is None:
        workspace_paths = payload.get("workspace_paths")
    if isinstance(workspace_paths, list):
        candidates.extend(Path(item) for item in workspace_paths if isinstance(item, str) and item.strip())
    if fallback_root is not None:
        candidates.append(Path(fallback_root))
    for candidate in candidates:
        try:
            found = project_finder(candidate)
        except Exception:
            found = None
        if found is not None:
            return found
    return None


def handle_hook_payload(
    payload: dict,
    *,
    project_finder: Callable[[Path], Path | None],
    context_loader: Callable[[Path], str],
    fallback_root: Path | None = None,
) -> dict:
    """Process one Antigravity hook event payload and return the JSON response."""
    if not isinstance(payload, dict):
        return {}
    event_name = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
    if event_name != "SessionStart":
        return {}
    project_root = find_hook_project(
        payload,
        project_finder=project_finder,
        fallback_root=fallback_root,
    )
    if project_root is None:
        return {}
    try:
        brief = context_loader(project_root).strip()
    except Exception:
        return {}
    if not brief:
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": brief}}]}


def handle_stdin(
    *,
    project_finder: Callable[[Path], Path | None],
    context_loader: Callable[[Path], str],
    fallback_root: Path | None = None,
    stream: TextIO | None = None,
) -> dict:
    """Read an Antigravity hook payload from stdin with safe empty fallback."""
    source = stream or sys.stdin
    try:
        raw = source.read()
        if not raw or not raw.strip():
            return {}
        payload = json.loads(raw)
    except Exception:
        return {}
    return handle_hook_payload(
        payload,
        project_finder=project_finder,
        context_loader=context_loader,
        fallback_root=fallback_root,
    )
