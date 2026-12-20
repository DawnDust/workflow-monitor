"""Small, loss-aware CLI views of the existing workflow facts."""

from __future__ import annotations

import json
from typing import Any


def pick(value: dict, names: tuple[str, ...]) -> dict:
    return {name: value[name] for name in names if name in value}


def verification_view(context: dict) -> dict:
    active = context.get("active_task") or {}
    verification = context.get("verification") or {}
    preflight = context.get("finish_preflight") or {}
    result = {
        "task_id": active.get("task_id"),
        "status": verification.get("status", "not-applicable"),
    }
    if verification:
        result.update(pick(verification, ("profile", "required_suites", "problems")))
        result["receipts"] = [
            pick(item, ("suite", "result", "tests", "failures"))
            for item in verification.get("receipts", [])
        ]
    if active:
        result["checkpoint_status"] = context.get("checkpoint_status", active.get("checkpoint_status"))
    result.update(pick(preflight, ("status", "blockers", "warnings")))
    pending_resources = preflight.get("pending_resources") or []
    if pending_resources:
        warn_messages = {
            item.get("message")
            for item in (result.get("warnings") or [])
            if isinstance(item, dict) and item.get("code") == "RESOURCE_PENDING"
        }
        unlisted = [
            item for item in pending_resources
            if not (isinstance(item, dict) and item.get("message") in warn_messages)
        ]
        if unlisted:
            result["pending_resources"] = unlisted
    if verification:
        result["verification_status"] = verification.get("status")
    result["next_actions"] = context.get("required_actions") or preflight.get("required_actions") or []
    return result


def _strip_default_tz(value: Any) -> Any:
    if isinstance(value, str) and value.endswith("（Asia/Shanghai）"):
        return value.removesuffix("（Asia/Shanghai）")
    return value


def _is_empty_blocker(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"", "无", "无。", "none", "none."}


def _format_alert_item(entry: Any) -> str:
    if not isinstance(entry, dict):
        return str(entry)
    summary = entry.get("summary")
    message = entry.get("message")
    if not message and isinstance(summary, dict):
        message = summary.get("zh-CN") or summary.get("en")
    elif not message and isinstance(summary, str):
        message = summary
    if not message:
        return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    next_action = entry.get("next_action")
    return f"{message}（{next_action}）" if next_action else str(message)


def _format_brief_list(field: str, items: list[Any]) -> str:
    if field == "receipts":
        formatted = []
        for item in items:
            if isinstance(item, dict):
                failures = item.get("failures") or 0
                suffix = f"/{failures}fail" if failures else ""
                formatted.append(f"{item.get('suite')}:{item.get('result')}({item.get('tests', 0)}{suffix})")
            else:
                formatted.append(str(item))
        return ",".join(formatted)
    if field == "problems":
        return "；".join(
            f"{item.get('suite')}:{item.get('reason')}（{item['command']}）"
            if isinstance(item, dict) and item.get("command")
            else (f"{item.get('suite')}:{item.get('reason')}" if isinstance(item, dict) else str(item))
            for item in items
        )
    if field in {"warnings", "blockers"}:
        return "；".join(_format_alert_item(item) for item in items)
    if field in {"next_actions", "next_steps", "acceptance", "required_suites"}:
        return "；".join(str(item) for item in items)
    return json.dumps(items, ensure_ascii=False, separators=(",", ":"))


def brief_context(context: dict) -> dict:
    active = context.get("active_task")
    git = pick(context.get("git_state") or {}, ("relation", "upstream_ref", "ahead", "behind", "error"))
    if not git.get("error"):
        git.pop("error", None)
    if (git.get("behind") or 0) == 0:
        git.pop("behind", None)
    if (
        git.get("relation") in {"synced", "local"}
        and not git.get("error")
        and (git.get("ahead") or 0) == 0
    ):
        git.pop("ahead", None)
    if not git.get("upstream_ref") or (git.get("relation") == "local" and not git.get("error")):
        git.pop("upstream_ref", None)
    result = {
        "contract": pick(context.get("contract") or {}, ("application_version", "core_read_order")),
        "branch": context.get("branch"),
        "git": git,
        "task": None,
    }
    if active:
        task = pick(active, ("task_id", "scope", "acceptance", "track", "lifecycle_phase"))
        task["changed_count"] = len(active.get("changed_paths") or [])
        state = context.get("overview_state") or context.get("state") or {}
        sources = context.get("field_sources") or {}
        for name in ("current_step", "judgment", "breakpoint", "blocker", "next_steps"):
            source = sources.get(name) or {}
            if name in state and (not sources or source.get("task_id") == active.get("task_id")):
                if name == "blocker" and _is_empty_blocker(state[name]):
                    continue
                task[name] = state[name]
        result["task"] = task
    else:
        handoffs = context.get("recent_handoffs") or []
        if handoffs:
            last = pick(handoffs[0], ("task_id", "occurred_at", "result"))
            if "occurred_at" in last:
                last["occurred_at"] = _strip_default_tz(last["occurred_at"])
            result["last_completed"] = last
    gate = verification_view(context)
    if not (
        active is None
        and gate.get("status") == "not-applicable"
        and not gate.get("blockers")
        and not gate.get("problems")
        and not gate.get("warnings")
        and not gate.get("next_actions")
    ):
        result["gate"] = gate
    return result


def markdown_view(value: dict, *, view: str) -> str:
    """Render every projected fact; no safety field is shortened for display."""
    labels = {
        "contract": "规范", "application_version": "版本", "schema_version": "Schema",
        "core_read_order": "规范入口", "branch": "分支", "git": "Git",
        "task": "活动任务", "task_id": "任务", "scope": "目标", "acceptance": "验收",
        "track": "轨道", "lifecycle_phase": "生命周期", "changed_count": "改动数",
        "current_step": "当前进展", "judgment": "判断", "breakpoint": "断点",
        "blocker": "阻塞", "next_steps": "下一步", "last_completed": "最近完成",
        "gate": "门禁", "status": "状态", "profile": "验证档位",
        "required_suites": "要求套件", "receipts": "回执", "problems": "回执问题",
        "checkpoint_status": "进展有效性", "verification_status": "测试状态",
        "blockers": "结束阻塞", "warnings": "警告", "next_actions": "必须执行",
    }
    lines = ["# " + ("结束门禁" if view == "verification" else "工作上下文")]
    active_task_id = value["task"].get("task_id") if isinstance(value.get("task"), dict) else None
    for key, item in value.items():
        if key == "task" and item is None:
            lines.append("- 活动任务：无")
        elif item is not None and item != [] and item != {}:
            label = labels.get(key, key)
            if isinstance(item, dict):
                parts = []
                rendered_blockers = ""
                if view == "brief" and key == "gate" and item.get("blockers"):
                    rendered_blockers = _format_brief_list("blockers", item["blockers"])
                for field, content in item.items():
                    if view == "brief" and key == "contract" and field == "core_read_order" and content == ["maintenance/CORE.md"]:
                        continue
                    if view == "brief" and key == "gate" and field == "task_id" and active_task_id and content == active_task_id:
                        continue
                    if view == "brief" and key == "gate" and field == "verification_status" and content == item.get("status"):
                        continue
                    if view == "brief" and key == "gate" and field == "problems" and isinstance(content, list) and rendered_blockers:
                        if all(
                            isinstance(p, dict)
                            and str(p.get("suite") or "") in rendered_blockers
                            and str(p.get("reason") or "") in rendered_blockers
                            and (not p.get("command") or str(p["command"]) in rendered_blockers)
                            for p in content
                        ):
                            continue
                    if view == "brief" and key == "gate" and field == "next_actions" and isinstance(content, list):
                        if rendered_blockers and all(str(action) in rendered_blockers for action in content):
                            continue
                    if content is not None and content != [] and content != {}:
                        if view == "brief" and isinstance(content, list):
                            rendered = _format_brief_list(field, content)
                        elif isinstance(content, (dict, list)):
                            rendered = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
                        else:
                            rendered = str(_strip_default_tz(content))
                        parts.append(f"{labels.get(field, field)}={rendered}")
                lines.append(f"- {label}：" + "；".join(parts))
            elif view == "brief" and key == "warnings" and isinstance(item, list):
                lines.append(f"- {label}：{_format_brief_list(key, item)}")
            else:
                rendered = json.dumps(item, ensure_ascii=False, separators=(",", ":")) if isinstance(item, list) else str(item)
                lines.append(f"- {label}：{rendered}")
    return "\n".join(lines) + "\n"


def compact_result(output: dict[str, Any], *, task_id: str | None = None) -> dict:
    result = pick(output, (
        "task_id", "attempt_id", "result", "branch", "track", "state", "git",
        "warnings", "deprecation_warnings", "next_actions", "next_step", "changed_count", "logs",
        "pending_resources", "resource_blockers", "verification_problems", "blocker", "recovery_conditions",
        "worktree", "base_commit", "next", "sync_failures",
        "workflow_id", "entrypoint",
    ))
    if result.get("task_id") is None and task_id is not None:
        result["task_id"] = task_id
    result.setdefault("result", "success")
    if "current_step" in output:
        result["current_step"] = output["current_step"]
    if "changed_paths" in output:
        result["changed_count"] = len(output["changed_paths"])
    if "verification" in output:
        result["verification"] = [pick(item, ("suite", "result", "tests", "failures")) for item in output["verification"]]
    return {
        key: value for key, value in result.items()
        if key == "result" or (value is not None and value != [] and value != {})
    }
