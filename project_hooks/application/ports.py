"""Structural interfaces used by application services."""

from __future__ import annotations

from typing import Any, Protocol


class SnapshotProvider(Protocol):
    def __call__(self) -> dict[str, Any]: ...
