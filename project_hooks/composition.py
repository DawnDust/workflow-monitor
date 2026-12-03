"""Application composition root.

This is the only non-UI module that intentionally knows both application
services and concrete infrastructure adapters.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import __version__
from .application.action_service import WorkflowActionService
from .application.query_service import WorkbenchQueryService
from .infrastructure.system.dashboard_views import DashboardViews
from .infrastructure.system.diagnostics import diagnostics_overview
from .infrastructure.system.project_search import ProjectSearch
from .infrastructure.system.updater import (
    check_latest_update,
    refresh_software_delivery,
    software_delivery_report,
)
from .infrastructure.system.workflow_views import checkout_model, primary_root, project_snapshot
from .ui.web.data_provider import WebWorkbenchDataProvider


def build_action_service(
    project_root: Path,
    *,
    state_provider: Callable[[], dict],
) -> WorkflowActionService:
    """Wire the read-only workflow live state projection."""
    return WorkflowActionService(
        project_root,
        state_provider=state_provider,
    )


def build_web_data_provider(model, classifier, *, branch=None, action_service=None):
    """Wire the read-only Web provider without allowing UI-to-CLI imports."""
    project_root = primary_root(model.repo_path)
    if project_root != model.repo_path:
        model = checkout_model(project_root, "main")

    def diagnostics():
        return diagnostics_overview(project_root, application_version=__version__)

    def load_events(limit: int = 200) -> list[dict]:
        return [
            event for event in model.records("events", limit)
            if not (event["event_type"] == "decision.recorded" or event["event_type"].startswith("workbench."))
        ]

    views = DashboardViews(project_root, model, ProjectSearch(project_root, model), diagnostics)
    queries = WorkbenchQueryService(
        snapshot_loader=model.dashboard_snapshot,
        classifier=classifier,
        diagnostics_loader=diagnostics,
        branch=branch,
        project_loader=lambda: project_snapshot(project_root, known_primary=True),
    )
    return WebWorkbenchDataProvider(
        project_root,
        queries,
        action_service=action_service,
        update_checker=lambda: check_latest_update(project_root),
        software_delivery_refresher=lambda release: refresh_software_delivery(project_root, release),
        software_delivery_checker=lambda: software_delivery_report(project_root),
        dashboard_loader=views.load,
        events_loader=load_events,
    )
