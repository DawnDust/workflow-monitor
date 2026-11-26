from __future__ import annotations

import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks.application.action_service import (
    ActionProtocolError,
    WorkflowActionService,
    lifecycle_step,
    state_token,
)
from project_hooks.composition import build_action_service
from project_hooks.core.lifecycle import finish_preflight
from project_hooks.infrastructure.system.finish_preflight import assemble_finish_preflight


def action_service(project_root: Path, *, state_provider) -> WorkflowActionService:
    return build_action_service(
        project_root, state_provider=state_provider,
    )


def stable_state(**updates):
    value = {
        "application_version": "1.5.0",
        "project_version": "1.5.0",
        "installed": True,
        "frozen": True,
        "branch": "main",
        "classification": {"kind": "stable", "track": "stable", "topic": None},
        "active_task": None,
        "sidecar": None,
        "writer_lock": None,
        "changed_paths": [],
        "dirty_paths": [],
        "worktree_signature": "clean",
        "journal_hash": "journal",
        "git": {"available": True, "relation": "synced", "head": "abc"},
        "attempt": None,
        "health_errors": [],
    }
    value.update(updates)
    return value


class WorkflowActionTests(unittest.TestCase):
    def test_folder_index_structured_action_remains_readonly_without_active_task(self):
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(Path(directory), state_provider=lambda: stable_state())
            self.assertTrue(service.availability("catalog.folder.index", {}).enabled)
            self.assertFalse(service.availability("catalog.folder.add", {"path": "resources/theory/new", "name": "New", "purpose": "Test"}).enabled)
    def test_blocked_result_keeps_hard_gates_and_reconcile_apply_requires_active_task(self):
        facts = {"checkpoint_status": "fresh", "result": "blocked",
                 "resource_blockers": [{"code": "RESOURCE_MISSING", "message": "missing file", "hard": False}],
                 "verification": {"problems": [{"suite": "full", "reason": "missing"}]}}
        self.assertEqual(finish_preflight(facts)["status"], "ready")
        facts["health_errors"] = ["database inconsistent"]
        self.assertEqual(finish_preflight(facts)["status"], "blocked")
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(Path(directory), state_provider=lambda: stable_state())
            self.assertTrue(service.availability("catalog.reconcile", {"apply": False}).enabled)
            self.assertFalse(service.availability("catalog.reconcile", {"apply": True}).enabled)

    def test_slow_snapshot_cache_starts_after_provider_finishes(self) -> None:
        calls = []

        def provider():
            calls.append(time.monotonic())
            time.sleep(0.3)
            return stable_state()

        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=provider,
            )
            service.snapshot(force=True)
            service.snapshot()
            self.assertEqual(len(calls), 1)

    def test_availability_matrix_uses_one_state_read_and_reports_readonly_statuses(self) -> None:
        calls = []

        def provider():
            calls.append(True)
            return stable_state()

        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=provider,
            )
            matrix = service.availability_matrix(force=True)
            self.assertEqual(len(calls), 1)
            statuses = {item.action_id: item.status for item in matrix.actions}
            self.assertEqual(statuses["task.start"], "needs_input")
            self.assertEqual(statuses["task.finish"], "blocked")
            self.assertNotIn("state.update", statuses)
            self.assertNotIn("workbench.external.add", statuses)
            self.assertEqual(len({item.availability.state_token for item in matrix.actions}), 1)

    def test_lifecycle_step_maps_sidecar_and_progress(self) -> None:
        self.assertEqual(lifecycle_step({})["key"], "idle")
        self.assertEqual(lifecycle_step({"sidecar": {"phase": "starting"}})["key"], "starting")
        self.assertEqual(lifecycle_step({"sidecar": {"phase": "finishing"}})["key"], "finishing")
        active = {"task_id": "task", "state_updated": False}
        self.assertEqual(lifecycle_step({"active_task": active, "changed_paths": []})["key"], "active")
        self.assertEqual(lifecycle_step({"active_task": active, "changed_paths": ["a"]})["key"], "working")
        stale = lifecycle_step({"active_task": active, "checkpoint_status": "stale"})
        self.assertEqual(stale["key"], "working")
        self.assertEqual(stale["warning"]["code"], "CHECKPOINT_STALE")
        active["state_updated"] = True
        self.assertEqual(lifecycle_step({
            "active_task": active, "checkpoint_status": "fresh",
            "finish_preflight": {"status": "blocked", "checkpoint_status": "fresh"},
            "worktree_quiet": False,
        })["key"], "progress-recorded")
        self.assertEqual(lifecycle_step({
            "active_task": active, "checkpoint_status": "fresh",
            "finish_preflight": {"status": "blocked", "checkpoint_status": "fresh"},
            "worktree_quiet": True,
        })["key"], "verification-required")
        self.assertEqual(lifecycle_step({
            "active_task": active, "checkpoint_status": "fresh",
            "finish_preflight": {"status": "ready", "checkpoint_status": "fresh"},
            "worktree_quiet": True,
        })["key"], "ready")

    def test_finish_preflight_unifies_checkpoint_verification_and_inference(self) -> None:
        blocked = finish_preflight({
            "checkpoint_status": "stale",
            "verification": {"problems": [{
                "suite": "full", "reason": "missing", "command": "python scripts/run_tests.py full",
            }]},
            "linked_stage_id": "stage",
            "project_updated": True,
        })
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(
            {item["code"] for item in blocked["blockers"]},
            {"CHECKPOINT_STALE", "VERIFICATION_MISSING"},
        )
        self.assertNotIn("route", blocked["inferred"])
        self.assertEqual(blocked["inferred"]["main_goal"], "changed")
        self.assertEqual(blocked["inferred"]["stage_review"], "reviewed-no-change")

        false_update = finish_preflight({
            "checkpoint_status": "fresh", "verification": {"problems": []},
            "linked_stage_id": "stage", "stage_changed": False, "stage_review": "updated",
        })
        self.assertEqual(false_update["status"], "blocked")
        self.assertEqual({item["code"] for item in false_update["blockers"]}, {"STAGE_REVIEW_INVALID"})

        conflict = finish_preflight({
            "checkpoint_status": "fresh", "verification": {"problems": []},
            "linked_stage_id": "stage", "stage_changed": True, "stage_review": "reviewed-no-change",
        })
        self.assertEqual(conflict["status"], "blocked")
        self.assertEqual({item["code"] for item in conflict["blockers"]}, {"STAGE_REVIEW_CONFLICT"})

        ready = finish_preflight({
            "checkpoint_status": "fresh", "verification": {"problems": []},
            "linked_stage_id": "stage", "stage_changed": True,
        })
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["inferred"]["stage_review"], "updated")

    def test_finish_preflight_assembler_owns_checkpoint_and_event_facts(self) -> None:
        record = {
            "task_id": "task-1",
            "declaration": {"verification_profile": "auto"},
        }
        base_events = [
            {"event_type": "project.profile_updated", "payload": {}},
            {"event_type": "stage.updated", "payload": {"stage_id": "stage-1"}},
        ]
        cases = {
            "missing": base_events,
            "legacy-unknown": base_events + [{"event_type": "task.checkpointed", "payload": {}}],
            "fresh": base_events + [{"event_type": "task.checkpointed", "payload": {"workspace_fingerprint": "current"}}],
            "stale": base_events + [{"event_type": "task.checkpointed", "payload": {"workspace_fingerprint": "old"}}],
        }
        with patch(
            "project_hooks.infrastructure.system.finish_preflight.work_content_fingerprint",
            return_value="current",
        ), patch(
            "project_hooks.infrastructure.system.finish_preflight.verify_receipts",
            return_value={"problems": []},
        ):
            for expected, events in cases.items():
                with self.subTest(expected=expected):
                    result = assemble_finish_preflight(
                        Path("."), record, events,
                        linked_stage_id="stage-1", changed_paths=["project_hooks/x.py"],
                    )
                    self.assertEqual(result["checkpoint_status"], expected)
                    self.assertTrue(result["facts"]["project_updated"])
                    self.assertTrue(result["facts"]["stage_changed"])
                    self.assertNotIn("route", result["inferred"])
                    self.assertEqual(result["inferred"]["main_goal"], "changed")

    def test_availability_explains_active_branch_version_and_update_blocks(self) -> None:
        state = stable_state()
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: dict(state),
            )
            self.assertTrue(service.availability("task.start").enabled)
            state["active_task"] = {
                "task_id": "task-1", "branch": "main", "state_updated": False,
            }
            state["sidecar"] = {"phase": "active"}
            blocked = service.availability("task.start", force=True)
            self.assertIn("ACTIVE_TASK_EXISTS", {item.code for item in blocked.blockers})
            state["project_version"] = "1.4.1"
            mismatch = service.availability("task.finish", force=True)
            self.assertIn("VERSION_MISMATCH", {item.code for item in mismatch.blockers})

    def test_availability_reports_writer_install_recovery_and_branch_rules(self) -> None:
        state = stable_state(
            installed=False,
            writer_lock={"status": "active", "pid": 999999, "command": "report"},
            classification={"kind": "exploration", "track": "research", "topic": "x"},
            branch="research/x",
            active_task={
                "task_id": "task", "branch": "main", "state_updated": False,
            },
            sidecar={"phase": "finishing"},
        )
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: dict(state),
            )
            blocked = service.availability("project.update", force=True)
            codes = {item.code for item in blocked.blockers}
            self.assertTrue({
                "WRITER_BUSY", "WORKFLOW_NOT_INSTALLED", "STABLE_BRANCH_REQUIRED",
                "ACTIVE_BRANCH_CHANGED", "RECOVERY_REQUIRED",
            }.issubset(codes))
            recover = service.availability("task.recover", force=True)
            self.assertNotIn("RECOVERY_REQUIRED", {item.code for item in recover.blockers})

    def test_finish_preflight_reports_health_confirmation_and_activity(self) -> None:
        state = stable_state(
            active_task={
                "task_id": "task", "branch": "main", "state_updated": True,
            },
            sidecar={"phase": "active"},
            health_errors=["database mismatch"],
        )
        fields = {
            "result": "completed", "note": "done", "writer_stopped": False,
        }
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: dict(state),
            )
            blocked = service.availability("task.finish", fields, force=True)
            codes = {item.code for item in blocked.blockers}
            self.assertIn("HEALTH_CHECK_FAILED", codes)
            self.assertNotIn("WRITER_CONFIRMATION_REQUIRED", codes)
            self.assertNotIn("WRITE_ACTIVITY_RECENT", codes)

    def test_update_preflight_explains_main_dirty_sync_and_frozen_requirements(self) -> None:
        state = stable_state(
            frozen=False, branch="research/x",
            classification={"kind": "exploration", "track": "research", "topic": "x"},
            dirty_paths=["paper.md"],
            git={"available": True, "relation": "ahead", "head": "abc"},
        )
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: dict(state),
            )
            with self.assertRaises(ActionProtocolError):
                service.availability("update.apply", force=True)
            check = service.availability("update.check", force=True)
            self.assertTrue(check.enabled)

    def test_field_validation_normalizes_lists_booleans_choices_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: stable_state(),
            )
            fields = service.validate_fields("task.start", {
                "kind": "code", "scope": " goal ", "acceptance": "one\n\ntwo",
                "track": "stable", "task_size": "small", "git_commit": "never",
            })
            self.assertEqual(fields["scope"], "goal")
            self.assertEqual(fields["acceptance"], ["one", "two"])
            with self.assertRaisesRegex(ActionProtocolError, "不能为空"):
                service.validate_fields("task.start", {"kind": "code", "scope": "", "acceptance": []})
            with self.assertRaisesRegex(ActionProtocolError, "允许的选项"):
                service.validate_fields("task.start", {
                    "kind": "invalid", "scope": "x", "acceptance": ["y"],
                })
            with self.assertRaisesRegex(ActionProtocolError, "最多"):
                service.validate_fields("project.update", {"description": "x" * 501})

    def test_removed_workbench_action_is_not_public(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: stable_state(),
            )
            with self.assertRaises(ActionProtocolError):
                service.availability("workbench.external.add", force=True)

    def test_worktree_requires_three_second_quiet_window(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: stable_state(),
            )
            self.assertFalse(service.snapshot(force=True)["worktree_quiet"])
            service._worktree_changed_at -= 4
            self.assertTrue(service.snapshot(force=True)["worktree_quiet"])

    def test_state_token_uses_task_git_and_worktree_identity(self) -> None:
        first = stable_state()
        second = stable_state(worktree_signature="changed")
        self.assertNotEqual(state_token(first), state_token(second))


class WorkflowActionIntegrationTests(unittest.TestCase):
    def test_dashboard_action_service_reports_readonly_availability_across_lifecycle(self) -> None:
        from project_hooks import __version__, cli
        from project_hooks.infrastructure.system.project_manager import initialize_project

        original_root = cli.ROOT
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Action Test"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "action@example.invalid"], cwd=root, check=True)
            initialize_project(root, __version__)
            try:
                cli.set_project_root(root)
                service = cli.dashboard_action_service()
                idle = service.availability_matrix(force=True)
                self.assertEqual(
                    {item.action_id: item.status for item in idle.actions}["task.start"],
                    "needs_input",
                )
                self.assertEqual(service.snapshot()["lifecycle_step"]["key"], "idle")
            finally:
                cli.set_project_root(original_root)


if __name__ == "__main__":
    unittest.main()
