"""Collect filesystem evidence for the pure task resource gate."""

from pathlib import Path

from ...core.catalog import is_missing_acknowledged
from ...core.resource_gate import normalize_references, task_resource_gate
from .resource_layout import catalog_consistency_issues, is_simulation_bundle


def inspect_task_resources(root, record, events, items, folders, changed_paths, *, config=None):
    references = []
    for source in [record.get("declaration", {})] + [e["payload"] for e in events
                                                     if e["event_type"] in {"task.started", "task.checkpointed"}]:
        references.extend(source.get("deliverable") or [])
    references = normalize_references(references)
    issues = (
        catalog_consistency_issues(root, items, folders)
        if config is None
        else catalog_consistency_issues(root, items, folders, config=config)
    )
    baseline = record.get("resource_baseline")
    if baseline is None:
        baseline = next((e["payload"].get("resource_baseline", []) for e in events if e["event_type"] == "task.started"), [])
    gate = task_resource_gate(baseline, issues, items, events, changed_paths, references)
    by_id = {i["item_id"]: i for i in items}
    structured = [ref for ref in references if ref.startswith(("catalog:", "path:"))]
    structured_set = set(structured)
    preexisting_missing_ids = set(gate.get("preexisting_missing_ids") or ())
    required = structured + ["catalog:" + value for value in gate["related_item_ids"]]
    seen = set()
    for reference in required:
        if reference in seen:
            continue
        seen.add(reference)
        prefix, value = reference.split(":", 1)
        item = by_id.get(value) if prefix == "catalog" else None
        # Archived or explicitly acknowledged missing catalog entries do not block the current task.
        if item and (item.get("status") == "archived" or is_missing_acknowledged(item)):
            continue
        # Pre-existing missing catalog files stay non-blocking warnings unless explicitly named as deliverables.
        if prefix == "catalog" and value in preexisting_missing_ids and reference not in structured_set:
            continue
        path = item.get("path") if item else value if prefix == "path" else None
        # A pathless catalog record may be a valid logical resource; an unknown ID cannot.
        if item and not path:
            continue
        valid = False
        if path:
            target = root / path
            try:
                target.resolve().relative_to(root.resolve())
                valid = (target.is_dir() if is_simulation_bundle(item) else target.is_file()) if item else target.exists()
            except ValueError:
                pass
        if not valid:
            gate["blockers"].append({"code": "TASK_RESOURCE_MISSING", "path": path or "",
                                     "item_id": value if prefix == "catalog" else None,
                                     "message": f"本任务交付物缺失: {reference}",
                                     "evidence": {"reference": reference}, "hard": False})
    return gate
