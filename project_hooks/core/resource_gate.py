"""Pure task relevance rules for resource issues and explicit references."""

from __future__ import annotations

from .catalog import is_missing_acknowledged


def normalize_references(values):
    result = []
    for value in values or []:
        text = str(value).strip()
        if not text:
            continue
        prefix, separator, target = text.partition(":")
        if separator and prefix in {"catalog", "path"}:
            target = target.replace("\\", "/").strip()
            if not target:
                raise ValueError("资料引用必须使用非空目标")
            if prefix == "path" and (target.startswith("/") or ":" in target
                                     or any(part in {"..", ""} for part in target.split("/"))):
                raise ValueError("资料引用必须是项目内的相对路径")
            normalized = prefix + ":" + target
        else:
            normalized = text.replace("\\", "/") if ("/" in text or "\\" in text) else text
        if normalized not in result:
            result.append(normalized)
    return result


def issue_key(issue):
    return (issue["code"], str(issue.get("item_id") or ""),
            str(issue.get("path") or "").casefold(), str(issue.get("source_path") or "").casefold())


def related_paths(left, right):
    left, right = left.casefold().rstrip("/"), right.casefold().rstrip("/")
    return bool(left and right) and (left == right or left.startswith(right + "/")
                                    or right.startswith(left + "/"))


def task_resource_gate(baseline, issues, items, events, changed_paths, references):
    touched = {e["payload"]["item_id"] for e in events
               if e["event_type"].startswith("catalog.") and e["payload"].get("item_id")}
    paths = list(changed_paths)
    paths.extend(e["payload"]["path"] for e in events
                 if e["event_type"] == "catalog.folder_upserted" and e["payload"].get("path"))
    for reference in references:
        if reference.startswith("catalog:"):
            touched.add(reference.split(":", 1)[1])
        elif reference.startswith("path:"):
            paths.append(reference.split(":", 1)[1])
    for item in items:
        if item.get("path") and any(related_paths(item["path"], path) for path in paths):
            touched.add(item["item_id"])
    paths.extend(item["path"] for item in items if item["item_id"] in touched and item.get("path"))
    by_id = {item["item_id"]: item for item in items if item.get("item_id")}
    previous = {issue_key(issue): issue for issue in baseline or []}
    preexisting_missing_ids = {
        str(issue.get("item_id"))
        for issue in baseline or []
        if issue.get("code") == "RESOURCE_MISSING" and issue.get("item_id")
    }
    blockers, pending = [], []
    for issue in issues:
        code = issue.get("code")
        item_id = issue.get("item_id")
        item = by_id.get(item_id) if item_id else None
        if code == "RESOURCE_MISSING" and item and is_missing_acknowledged(item):
            continue
        old = previous.get(issue_key(issue))
        if issue.get("hard"):
            blockers.append(issue)
            continue
        # Pre-existing missing catalog files stay non-blocking warnings for the task.
        if code == "RESOURCE_MISSING" and old is not None:
            pending.append(issue)
            continue
        relevant = (item_id in touched or
                    any(related_paths(str(issue.get("path") or ""), path)
                        or related_paths(str(issue.get("source_path") or ""), path) for path in paths))
        unchanged = old is not None and old.get("evidence") == issue.get("evidence")
        if unchanged and not relevant:
            pending.append(issue)
        else:
            blockers.append(issue)
    return {
        "blockers": blockers,
        "pending": pending,
        "related_item_ids": sorted(touched),
        "preexisting_missing_ids": sorted(preexisting_missing_ids),
    }
