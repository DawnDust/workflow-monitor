"""Presentation-neutral data provider for the local Dashboard."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from ...application.action_service import WorkflowActionService
from ...application.query_service import WorkbenchQueryService


class WebWorkbenchDataProvider:
    def __init__(
        self,
        project_root: Path,
        queries: WorkbenchQueryService,
        *,
        action_service: WorkflowActionService | None = None,
        update_checker: Callable[[], dict],
        software_delivery_refresher: Callable[[dict], dict],
        software_delivery_checker: Callable[[], dict] | None = None,
        dashboard_loader: Callable | None = None,
        events_loader: Callable[[int], list[dict]] | None = None,
    ):
        self._project_root = project_root.resolve()
        self.queries = queries
        self.action_service = action_service
        self.update_checker = update_checker
        self.software_delivery_refresher = software_delivery_refresher
        self.software_delivery_checker = software_delivery_checker
        self.dashboard_loader = dashboard_loader
        self.events_loader = events_loader

    @property
    def project_root(self) -> Path:
        return self._project_root

    def load(self) -> dict:
        return self.queries.load()

    def load_view(self, view: str, *, force: bool = False) -> dict:
        if self.dashboard_loader is None:
            return self.load()
        return self.dashboard_loader(view, force=force)

    def load_events(self, limit: int = 200) -> list[dict]:
        if self.events_loader is not None:
            return self.events_loader(limit)
        return list(self.load().get("events") or [])[:limit]

    def check_for_updates(self) -> dict:
        return self.update_checker()

    def refresh_software_delivery(self, release: dict) -> dict:
        return self.software_delivery_refresher(release)
