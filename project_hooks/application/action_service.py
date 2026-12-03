"""Read-only workflow live state snapshot projection."""

from __future__ import annotations

import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from ..core.actions import state_token
from ..core.lifecycle import lifecycle_step

__all__ = ["WorkflowActionService", "lifecycle_step", "state_token"]


class WorkflowActionService:
    def __init__(
        self,
        project_root: Path,
        *,
        state_provider: Callable[[], dict[str, Any]],
    ):
        self.project_root = project_root.resolve()
        self.state_provider = state_provider
        self._worktree_signature: str | None = None
        self._worktree_changed_at = time.monotonic()
        self._snapshot_cache: dict[str, Any] | None = None
        self._snapshot_cached_at = 0.0

    def snapshot(self, *, force: bool = False, max_age: float = 0.25) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._snapshot_cache is not None and now - self._snapshot_cached_at < max_age:
            state = deepcopy(self._snapshot_cache)
        else:
            state = self.state_provider()
            self._snapshot_cache = deepcopy(state)
            # The cache age starts after the provider returns.  Git-backed state
            # can take longer than the cache window itself; using the start time
            # made every subsequent call miss the cache during Dashboard boot.
            self._snapshot_cached_at = time.monotonic()
        signature = str(state.get("worktree_signature") or "")
        if self._worktree_signature is None:
            self._worktree_signature = signature
            self._worktree_changed_at = time.monotonic()
        elif signature != self._worktree_signature:
            self._worktree_signature = signature
            self._worktree_changed_at = time.monotonic()
        quiet_seconds = max(0.0, time.monotonic() - self._worktree_changed_at)
        state["worktree_quiet_seconds"] = round(quiet_seconds, 1)
        state["worktree_quiet"] = quiet_seconds >= 3.0
        state["lifecycle_step"] = lifecycle_step(state)
        state["state_token"] = state_token(state)
        return state
