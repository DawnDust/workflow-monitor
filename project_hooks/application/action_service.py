"""Read-only workflow action availability projection."""

from __future__ import annotations

import os
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from .. import __version__
from ..core.actions import *
from ..core.actions import _normalized_fields
from ..core.lifecycle import lifecycle_step, finish_preflight


def _block(code: str, message: str, evidence: str = "", next_action: str | None = None) -> ActionBlocker:
    return ActionBlocker(code, message, evidence, next_action)


class WorkflowActionService:
    def __init__(
        self,
        project_root: Path,
        *,
        state_provider: Callable[[], dict[str, Any]],
        application_version: str = __version__,
        schema_version: int = 6,
    ):
        self.project_root = project_root.resolve()
        self.state_provider = state_provider
        self.application_version = application_version
        self.schema_version = schema_version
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
            # made every subsequent action miss the cache during Dashboard boot.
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
        state["last_worktree_change"] = (
            "至少 3 秒前" if state["worktree_quiet"] else f"{quiet_seconds:.1f} 秒前"
        )
        state["lifecycle_step"] = lifecycle_step(state)
        state["state_token"] = state_token(state)
        return state

    def availability(
        self, action_id: str, fields: dict[str, Any] | None = None, *, force: bool = False,
        state: dict[str, Any] | None = None,
    ) -> ActionAvailability:
        spec = action_spec(action_id)
        state = deepcopy(state) if state is not None else self.snapshot(force=force)
        active = state.get("active_task")
        branch_kind = (state.get("classification") or {}).get("kind")
        writer = state.get("writer_lock") or {}
        blockers: list[ActionBlocker] = []
        warnings: list[ActionBlocker] = []

        if writer.get("status") == "active" and int(writer.get("pid") or 0) != os.getpid():
            blockers.append(_block(
                "WRITER_BUSY", "项目正被另一个写动作占用",
                f"PID={writer.get('pid')}，动作={writer.get('command') or '未知'}", "refresh",
            ))
        if not state.get("installed") and action_id not in {
            "install", "health.check", "db.verify", "update.check"
        }:
            blockers.append(_block(
                "WORKFLOW_NOT_INSTALLED", "当前仓库尚未安装工作流 Hook",
                "无法找到此项目配置的工作流提交钩子", "install",
            ))
        version_mismatch = bool(
            state.get("project_version") and state.get("application_version")
            and state["project_version"] != state["application_version"]
        )
        if version_mismatch and action_id not in {
            "update.check", "health.check", "db.verify", "install"
        }:
            blockers.append(_block(
                "VERSION_MISMATCH", "项目模板与当前 EXE 版本不一致",
                f"项目 {state.get('project_version')} / EXE {state.get('application_version')}", "update.check",
            ))
        if spec.requires_active and not active:
            blockers.append(_block("ACTIVE_TASK_REQUIRED", "该动作需要活动工作周期", "当前没有活动任务", "task.start"))
        if spec.requires_idle and active:
            blockers.append(_block(
                "NO_ACTIVE_TASK_REQUIRED", "该动作要求先完成当前工作周期",
                f"活动任务 {active.get('task_id')}", "task.finish",
            ))
        if spec.requires_stable and branch_kind != "stable":
            blockers.append(_block(
                "STABLE_BRANCH_REQUIRED", "该动作只能在稳定分支执行",
                f"当前分支 {state.get('branch')}（{branch_kind or '未知'}）",
            ))
        if spec.requires_exploration and branch_kind != "exploration":
            blockers.append(_block(
                "EXPLORATION_BRANCH_REQUIRED", "该动作需要探索分支",
                f"当前分支 {state.get('branch')}（{branch_kind or '未知'}）",
            ))
        if spec.requires_frozen and not state.get("frozen"):
            blockers.append(_block("FROZEN_EXE_REQUIRED", "软件更新只能由项目根目录的冻结 EXE 执行"))
        if active and active.get("branch") and active.get("branch") != state.get("branch"):
            blockers.append(_block(
                "ACTIVE_BRANCH_CHANGED", "任务期间分支已经变化",
                f"任务分支 {active.get('branch')} / 当前 {state.get('branch')}", "task.recover",
            ))
        sidecar = state.get("sidecar") or {}
        pending_report = bool((sidecar.get("record") or {}).get("pending_report"))
        if (sidecar.get("phase") in {"starting", "finishing"} or pending_report) and action_id not in {
            "task.recover", "task.recover_skip_commit", "task.abandon", "health.check", "db.verify"
        }:
            blockers.append(_block(
                "RECOVERY_REQUIRED", "活动任务处于未完成的事务阶段",
                f"阶段 {sidecar.get('phase')}", "task.recover",
            ))
        if action_id == "task.start" and active:
            blockers.append(_block("ACTIVE_TASK_EXISTS", "已有活动工作周期", str(active.get("task_id")), "task.finish"))
        if action_id == "catalog.reconcile" and fields and fields.get("apply") and not active:
            blockers.append(_block("ACTIVE_TASK_REQUIRED", "应用资料修复前必须 start", next_action="task.start"))
        if action_id == "task.recover" and not active and not sidecar:
            blockers.append(_block(
                "NO_RECOVERABLE_TASK", "当前没有可恢复的工作周期",
                "活动任务和恢复 sidecar 均不存在", "refresh",
            ))
        if action_id == "task.recover" and sidecar and not pending_report and sidecar.get("phase") not in {"starting", "finishing", "invalid"}:
            blockers.append(_block(
                "NO_RECOVERY_NEEDED", "当前工作周期不需要恢复",
                f"当前阶段：{sidecar.get('phase') or 'active'}", "report",
            ))
        if action_id == "task.recover_skip_commit" and sidecar.get("phase") != "finishing":
            blockers.append(_block(
                "FINISH_RECOVERY_REQUIRED", "仅能在结束阶段自动提交持续失败时跳过提交",
                f"当前恢复阶段：{sidecar.get('phase') or '无'}", "task.recover",
            ))
        if action_id == "task.finish" and active:
            preflight = state.get("finish_preflight")
            if fields and preflight and preflight.get("facts"):
                facts = deepcopy(preflight["facts"])
                facts["result"] = fields.get("result") or "completed"
                if fields.get("current_step") or fields.get("note"):
                    facts["checkpoint_status"] = "fresh"
                facts["stage_review"] = fields.get("stage_review") or facts.get("stage_review")
                verification = facts.get("verification") or {}
                verification["problems"] = [item for item in verification.get("problems", [])
                                            if item.get("suite") not in state.get("automatic_verification_suites", [])]
                facts["verification"] = verification
                preflight = finish_preflight(facts)
            for item in (preflight or {}).get("blockers", []):
                blockers.append(_block(
                    str(item.get("code")), str(item.get("message")),
                    next_action=item.get("next_action"),
                ))
            if preflight is None and state.get("health_errors"):
                blockers.append(_block(
                    "HEALTH_CHECK_FAILED", "项目检查尚未通过",
                    "；".join(str(item) for item in state.get("health_errors") or []), "health.check",
                ))
        if action_id == "install" and state.get("installed") and not (fields or {}).get("force"):
            warnings.append(_block("ALREADY_INSTALLED", "当前项目已安装工作流；通常无需重复安装"))

        return ActionAvailability(not blockers, blockers, warnings, state["state_token"], spec.confirmation_level)

    def availability_matrix(
        self,
        fields_by_action: dict[str, dict[str, Any]] | None = None,
        *,
        force: bool = False,
        max_age: float = 0.25,
    ) -> ActionAvailabilityMatrix:
        """Calculate every action from one state read for the read-only Dashboard."""
        state = self.snapshot(force=force, max_age=max_age)
        supplied = fields_by_action or {}
        writer = state.get("writer_lock") or {}
        writer_running = writer.get("status") == "active"
        statuses: list[ActionStatus] = []
        for spec in action_specs():
            if not spec.dashboard_visible:
                continue
            fields = supplied.get(spec.action_id) or {}
            availability = self.availability(spec.action_id, fields or None, state=state)
            missing = tuple(
                field_spec.label
                for field_spec in spec.fields
                if field_spec.required
                and field_spec.default in (None, "", [], False)
                and fields.get(field_spec.name) in (None, "", [], False)
            )
            if writer_running and writer.get("command") == spec.action_id:
                status = "running"
            elif availability.blockers:
                status = "blocked"
            elif missing:
                status = "needs_input"
            else:
                status = "available"
            statuses.append(ActionStatus(
                spec.action_id, spec.label, spec.category, status, missing, availability,
            ))
        return ActionAvailabilityMatrix(state, tuple(statuses), state["state_token"])

    def validate_fields(self, action_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        return _normalized_fields(action_spec(action_id), fields)
