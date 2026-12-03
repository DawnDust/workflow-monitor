from __future__ import annotations

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks.application.action_service import (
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
    def test_blocked_result_keeps_hard_gates(self) -> None:
        facts = {
            "checkpoint_status": "fresh", "result": "blocked",
            "resource_blockers": [{"code": "RESOURCE_MISSING", "message": "missing file", "hard": False}],
            "verification": {"problems": [{"suite": "full", "reason": "missing"}]},
        }
        self.assertEqual(finish_preflight(facts)["status"], "ready")
        facts["health_errors"] = ["database inconsistent"]
        self.assertEqual(finish_preflight(facts)["status"], "blocked")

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

    def test_worktree_requires_three_second_quiet_window(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = action_service(
                Path(directory), state_provider=lambda: stable_state(),
            )
            snap = service.snapshot(force=True)
            self.assertFalse(snap["worktree_quiet"])
            self.assertNotIn("last_worktree_change", snap)
            service._worktree_changed_at -= 4
            self.assertTrue(service.snapshot(force=True)["worktree_quiet"])

    def test_state_token_uses_task_git_and_worktree_identity(self) -> None:
        first = stable_state()
        second = stable_state(worktree_signature="changed")
        self.assertNotEqual(state_token(first), state_token(second))


class WorkflowActionIntegrationTests(unittest.TestCase):
    def test_dashboard_action_service_reports_readonly_snapshot_across_lifecycle(self) -> None:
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
                snap = service.snapshot(force=True)
                self.assertEqual(snap["lifecycle_step"]["key"], "idle")
                self.assertTrue(snap["state_token"])
            finally:
                cli.set_project_root(original_root)


if __name__ == "__main__":
    unittest.main()
