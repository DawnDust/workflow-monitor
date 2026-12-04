from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from project_hooks import __version__
from project_hooks.core.events import new_event
from project_hooks.infrastructure.git.client import run as git
from project_hooks.infrastructure.git.worktrees import invoke_workflow, repository_context
from project_hooks.infrastructure.persistence.project_registry import registry_for, ProjectRegistry, RegistryError
from project_hooks.infrastructure.persistence.store import append_events, load_events, record_events, sync_registry_events
from project_hooks.infrastructure.persistence.transaction import mutation_lock
from project_hooks.infrastructure.system.project_manager import initialize_project
from project_hooks.infrastructure.system.multi_worktree import enable, merge_events, snapshot, process_identity
from project_hooks.infrastructure.system.worktree_migration import plan_migration, migrate_project
from project_hooks.infrastructure.system.workflow_views import checkout_model, workflow_snapshot
from project_hooks.infrastructure.system.dashboard_views import DashboardViews
from project_hooks.infrastructure.system.project_search import ProjectSearch
from project_hooks.infrastructure.system.verification import verification_fingerprint
from project_hooks.infrastructure.persistence.search_projection import search_records


class MultiWorktreeTests(unittest.TestCase):
    def test_search_skips_integration_for_unvalidated_explorations(self):
        model = checkout_model(self.root, "main")
        events = [new_event("exploration.recorded", branch="experiment/" + result, task_id=None,
            payload={"branch": "experiment/" + result, "goal": result, "result": result,
                     "evidence": "saved", "disposition_ref": ""}, timezone="UTC")
            for result in ["active", "negative", "inconclusive", "paused"]]
        with patch.object(model, "_exploration_integration_status", side_effect=AssertionError("unneeded Git proof")):
            records = search_records(model, events)
        self.assertEqual(len(records), 4)
        self.assertTrue(all(item["merge_status_code"] == "not_applicable" for item in records))

    def test_integration_reader_reuses_objects_but_checks_each_event(self):
        from project_hooks.infrastructure.git import client
        head = git(self.root, ["rev-parse", "HEAD"]).stdout.strip()
        reader = client.IntegrationEvidenceReader(self.root, {"refs/heads/main": head, "refs/heads/source": head})
        event_id = load_events(self.root / "maintenance/events.jsonl")[0]["event_id"]
        with patch.object(client, "run", wraps=client.run) as calls:
            result = reader.evidence("refs/heads/main", "refs/heads/source",
                required_path="maintenance/events.jsonl", required_text=event_id)
            self.assertEqual(result["state"], "merged")
            count = calls.call_count
            self.assertEqual(reader.evidence("refs/heads/main", "refs/heads/source",
                required_path="maintenance/events.jsonl", required_text=event_id), result)
            missing = reader.evidence("refs/heads/main", "refs/heads/source",
                required_path="maintenance/events.jsonl", required_text="missing-event")
            self.assertEqual(missing["reason"], "source_record_missing")
            self.assertEqual(calls.call_count, count)

    def test_search_warning_cache_retries_without_rebuilding_each_refresh(self):
        search = ProjectSearch(self.root, checkout_model(self.root, "main"))
        events = load_events(self.root / "maintenance/events.jsonl")
        with patch.object(search, "events", side_effect=[OSError("temporarily unavailable"), events]) as reads:
            with patch("project_hooks.infrastructure.system.project_search.time.monotonic", return_value=100):
                first = search.load()
            self.assertTrue(first["search_warnings"])
            with patch("project_hooks.infrastructure.system.project_search.time.monotonic", return_value=105):
                self.assertIs(search.load(), first)
            self.assertEqual(reads.call_count, 1)
            with patch("project_hooks.infrastructure.system.project_search.time.monotonic", return_value=111):
                recovered = search.load()
            self.assertFalse(recovered["search_warnings"])
            self.assertEqual(reads.call_count, 2)

    def test_search_cache_invalidates_on_journal_and_ref_changes(self):
        search = ProjectSearch(self.root, checkout_model(self.root, "main"))
        first = search.load()
        self.assertIs(search.load(), first)
        append_events(self.root / "maintenance/events.jsonl", self.root / ".project_hooks", [
            new_event("catalog.item_upserted", branch="main", task_id=None,
                payload={"item_id": "cache-resource", "kind": "theory", "title": "New resource",
                         "path": "resources/theory/cache.md"}, timezone="UTC")])
        changed = search.load()
        self.assertTrue(any(row["record_id"] == "cache-resource" for row in changed["search_index"]))
        reader = search.integration_reader
        git(self.root, ["branch", "new-ref"])
        self.assertIsNot(search.load(), changed)
        self.assertIsNot(search.integration_reader, reader)
        self.assertIn("refs/heads/new-ref", search.integration_reader.refs)

    @classmethod
    def setUpClass(cls):
        cls.seed_temp = tempfile.TemporaryDirectory(prefix="workflow-mw-seed-")
        cls.seed_root = Path(cls.seed_temp.name) / "seed"
        cls.seed_root.mkdir()
        git(cls.seed_root, ["init", "-b", "main"])
        git(cls.seed_root, ["config", "user.name", "Test"])
        git(cls.seed_root, ["config", "user.email", "test@example.invalid"])
        initialize_project(cls.seed_root, __version__, unified=False)
        (cls.seed_root / "shared.txt").write_text("first\nsecond\n", encoding="utf-8")
        git(cls.seed_root, ["-c", "core.hooksPath=", "add", "."])
        git(cls.seed_root, ["-c", "core.hooksPath=", "commit", "-m", "baseline"])
        git(cls.seed_root, ["gc", "--quiet"])

    @classmethod
    def tearDownClass(cls):
        cls.seed_temp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="workflow parallel ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "Project with spaces"
        shutil.copytree(self.seed_root, self.root)

    def command(self, root, *arguments, success=True):
        result = invoke_workflow(root, list(arguments))
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        return result

    def activate(self):
        result = enable(self.root, apply=True)
        self.assertFalse(result["conflicts"])
        return registry_for(self.root)

    def start(self, topic="alpha"):
        return self.command(self.root, "start", "--kind", "docs", "--scope", topic, "--acceptance", "inspect output", "--track", "experiment", "--topic", topic, "--stage", "none", "--without-stage-reason", "software test", "--git-commit", "never")

    def test_three_real_worktrees_parallel_and_project_progress(self):
        self.activate()
        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks = list(pool.map(self.start, ("alpha", "beta", "gamma")))
        self.assertEqual(len({t["task_id"] for t in tasks}), 3)
        for task in tasks:
            self.assertTrue(Path(task["worktree"]).name.startswith(task["task_id"] + "-"))
            self.assertIn("/" + task["task_id"] + "-", task["branch"])
            self.command(Path(task["worktree"]), "report", "--current-step", "progress " + task["task_id"])
        data = self.command(self.root, "status", "--all")
        self.assertEqual(len(data["tasks"]), 3)
        self.assertTrue(all(t["current_step"].startswith("progress") for t in data["tasks"]))
        self.assertEqual(data["pending_events"], 0)
        identities = [e["event_id"] for t in tasks for e in load_events(Path(t["worktree"]) / "maintenance/events.jsonl") if e.get("task_id") == t["task_id"]]
        self.assertEqual(len(identities), len(set(identities)))

    def test_same_tree_refuses_second_task_pause_resume_and_finish(self):
        registry = self.activate()
        task = self.start()
        path = Path(task["worktree"])
        rejected = self.command(path, "start", "--kind", "docs", "--scope", "second", "--acceptance", "done", success=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.command(path, "task", "pause", "--reason", "waiting", "--next", "continue tomorrow")
        self.assertEqual(registry.task(task["task_id"])["status"], "paused")
        rejected = self.command(path, "report", "--current-step", "must resume", success=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.command(path, "task", "resume")
        self.command(path, "end", "--result", "completed", "--note", "done", "--attempt-state", "negative", "--evidence", "test fixture", "--conclusion", "no research result")
        self.assertEqual(registry.task(task["task_id"])["status"], "completed")

    def test_dirty_main_and_active_stable_do_not_block_creation(self):
        registry = self.activate()
        stable = self.command(self.root, "start", "--kind", "docs", "--scope", "main work", "--acceptance", "done", "--git-commit", "never")
        (self.root / "shared.txt").write_text("uncommitted main\n")
        task = self.start()
        self.assertEqual(registry.task(stable["task_id"])["status"], "active")
        self.assertEqual((Path(task["worktree"]) / "shared.txt").read_text(), "first\nsecond\n")

    def test_registry_reservations_unique_across_processes_and_over_999(self):
        registry = self.activate()
        with registry.transaction() as connection:
            connection.execute("INSERT INTO counters VALUES ('20261117',999)")
        task = registry.reserve(self.root, "20261117", track="experiment", topic="counter")
        self.assertEqual(task["task_id"], "20261117-1000")
        self.assertNotEqual(registry.reserve(self.root, "20261118", track="experiment", topic="next")["task_id"], task["task_id"])

    def test_log_preserves_original_bytes_and_id_content_conflicts(self):
        log = self.root / "maintenance/events.jsonl"
        initial = new_event("example", branch="main", task_id=None, payload={"text": "研究"}, timezone="UTC")
        raw = (json.dumps(initial, ensure_ascii=False, indent=None) + "\r\n\r\n").encode("utf-8")
        log.write_bytes(raw)
        addition = new_event("example", branch="main", task_id=None, payload={}, timezone="UTC")
        append_events(log, self.root / ".project_hooks", [initial, addition, addition])
        self.assertTrue(log.read_bytes().startswith(raw))
        self.assertEqual(len(load_events(log)), 2)
        corrupt = {**addition, "payload": {"different": True}}
        before = log.read_bytes()
        with self.assertRaises(RuntimeError):
            append_events(log, self.root / ".project_hooks", [corrupt])
        self.assertEqual(log.read_bytes(), before)

    def test_outbox_survives_failure_and_retries_without_duplicates(self):
        registry = self.activate()
        task = self.start()
        path = Path(task["worktree"])
        event = new_event("example", branch=task["branch"], task_id=task["task_id"], payload={}, timezone="UTC")
        registry.record_events(path, [event])
        with patch("project_hooks.infrastructure.persistence.store.append_events", side_effect=OSError("disk unavailable")):
            failures = sync_registry_events(registry)
        self.assertTrue(failures)
        self.assertTrue(registry.pending())
        self.assertFalse(sync_registry_events(registry))
        self.assertFalse(sync_registry_events(registry))
        self.assertEqual(sum(e["event_id"] == event["event_id"] for e in load_events(path / "maintenance/events.jsonl")), 1)

    def test_other_tree_writer_does_not_block_report(self):
        self.activate()
        first, second = self.start("alpha"), self.start("beta")
        with mutation_lock(Path(first["worktree"]) / ".project_hooks", command="long-test"):
            self.command(Path(second["worktree"]), "report", "--current-step", "independent")
        self.assertEqual(next(t for t in snapshot(self.root)["tasks"] if t["task_id"] == second["task_id"])["current_step"], "independent")

    def test_file_overlap_and_research_decision_invalidated_on_change(self):
        registry = self.activate()
        first, second = self.start("alpha"), self.start("beta")
        for task, value in ((first, "left"), (second, "right")):
            path = Path(task["worktree"])
            (path / "shared.txt").write_text(value)
            event = new_event("stage.updated", branch=task["branch"], task_id=task["task_id"], payload={"stage_id": "same-stage", "summary": value}, timezone="UTC")
            registry.record_events(path, [event])
        data = snapshot(self.root)
        self.assertIn("path:shared.txt", {c["object"] for c in data["conflicts"]})
        conflict = next(c for c in data["conflicts"] if c["object"] == "stage:same-stage")
        rejected = self.command(self.root, "conflict", "resolve", conflict["conflict_id"], "--fingerprint", conflict["fingerprint"], "--decision", "retain both", "--reason", "need evidence", "--evidence", "two sources", success=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.command(self.root, "conflict", "resolve", conflict["conflict_id"], "--fingerprint", conflict["fingerprint"], "--decision", "retain both", "--reason", "need evidence", "--evidence", "two sources", "--confirmed")
        path = Path(first["worktree"])
        event = new_event("stage.updated", branch=first["branch"], task_id=first["task_id"], payload={"stage_id": "same-stage", "summary": "new evidence"}, timezone="UTC")
        registry.record_events(path, [event])
        conflict = next(c for c in snapshot(self.root)["conflicts"] if c["object"] == "stage:same-stage")
        self.assertEqual(conflict["status"], "pending")
        self.assertTrue(conflict["previous_decision_stale"])

    def test_removed_worktree_keeps_task_and_marks_unverified(self):
        registry = self.activate()
        task = self.start()
        git(self.root, ["worktree", "remove", "--force", task["worktree"]])
        data = snapshot(self.root)
        self.assertEqual(registry.task(task["task_id"])["status"], "active")
        self.assertEqual(data["tasks"][0]["verification"], "状态待核实")
        self.command(self.root, "task", "abandon", "--task-id", task["task_id"], "--reason", "explicitly abandoned")
        self.assertEqual(registry.task(task["task_id"])["status"], "abandoned")

    def test_migration_imports_legacy_active_without_overwriting(self):
        legacy = self.command(self.root, "start", "20261117_legacy_001", "--kind", "docs", "--scope", "old", "--acceptance", "done", "--git-commit", "never")
        original = (self.root / ".project_hooks/active-task.json").read_bytes()
        registry = self.activate()
        self.assertEqual(registry.active(self.root)["task_id"], legacy["task_id"])
        self.assertEqual((self.root / ".project_hooks/active-task.json").read_bytes(), original)

    def test_merge_driver_deduplicates_and_rejects_changed_baseline(self):
        folder = Path(self.temp.name)
        base, ours, theirs = (folder / name for name in ("base", "ours", "theirs"))
        seed = new_event("example", branch="main", task_id=None, payload={}, timezone="UTC")
        left = new_event("example", branch="main", task_id=None, payload={"left": 1}, timezone="UTC")
        right = new_event("example", branch="main", task_id=None, payload={"right": 1}, timezone="UTC")
        for path, events in ((base, [seed]), (ours, [seed, left]), (theirs, [seed, left, right])):
            path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        before = ours.read_bytes()
        merge_events(base, ours, theirs)
        self.assertTrue(ours.read_bytes().startswith(before))
        self.assertEqual(len(load_events(ours)), 3)
        theirs.write_text(json.dumps(right) + "\n")
        with self.assertRaises(RuntimeError):
            merge_events(base, ours, theirs)

    def test_current_process_identity_is_stable(self):
        self.assertEqual(process_identity(os.getpid()), process_identity(os.getpid()))

    def test_duplicate_legacy_ids_and_event_content_are_quarantined(self):
        other = Path(self.temp.name) / "legacy second"
        git(self.root, ["worktree", "add", "-b", "experiment/legacy", str(other)])
        for root in (self.root, other):
            self.command(root, "start", "20261117_duplicate_001", "--kind", "docs", "--scope", "legacy", "--acceptance", "done", "--track", "stable" if root == self.root else "experiment", "--stage", "none", "--without-stage-reason", "test", "--git-commit", "never")
        first = new_event("example", branch="main", task_id=None, payload={"side": "first"}, timezone="UTC")
        second = {**first, "payload": {"side": "second"}}
        append_events(self.root / "maintenance/events.jsonl", self.root / ".project_hooks", [first])
        append_events(other / "maintenance/events.jsonl", other / ".project_hooks", [second])
        before = (other / ".project_hooks/active-task.json").read_bytes()
        preview = enable(self.root)
        kinds = {c["kind"] for c in preview["conflicts"]}
        self.assertIn("duplicate_task_id", kinds)
        self.assertIn("event_content", kinds)
        result = enable(self.root, apply=True)
        self.assertTrue(result["conflicts"])
        self.assertEqual((other / ".project_hooks/active-task.json").read_bytes(), before)
        self.assertIsNone(registry_for(self.root).active(other))

    def test_crash_after_reservation_can_recover_start(self):
        registry = self.activate()
        task = registry.reserve(self.root, "20261117", track="experiment", topic="recover")
        arguments = ["start", task["task_id"], "--kind", "docs", "--scope", "recover", "--acceptance", "done", "--track", "experiment", "--topic", "recover", "--stage", "none", "--without-stage-reason", "test", "--git-commit", "never"]
        registry.prepare(task["task_id"], arguments, git(self.root, ["rev-parse", "HEAD"]).stdout.strip())
        result = self.command(self.root, "task", "recover", "--task-id", task["task_id"])
        self.assertTrue(result["recovered"])
        self.assertEqual(registry.task(task["task_id"])["status"], "active")

    def test_expired_heartbeat_marks_diagnostic_without_changing_state(self):
        registry = self.activate()
        task = self.start()
        with registry.transaction() as connection:
            connection.execute("UPDATE tasks SET updated_at='2000-01-01T00:00:00+00:00' WHERE task_id=?", (task["task_id"],))
        self.assertIn("24 小时未更新", snapshot(self.root)["tasks"][0]["issues"])
        self.assertEqual(registry.task(task["task_id"])["status"], "active")
        self.command(self.root, "task", "heartbeat", "--task-id", task["task_id"])
        self.assertNotIn("24 小时未更新", snapshot(self.root)["tasks"][0]["issues"])

    def test_git_squash_invokes_installed_driver_and_preserves_prefix(self):
        self.activate()
        git(self.root, ["-c", "core.hooksPath=", "add", "."])
        git(self.root, ["-c", "core.hooksPath=", "commit", "-m", "enable"])
        task = self.start()
        path = Path(task["worktree"])
        self.command(path, "report", "--current-step", "branch event")
        git(path, ["-c", "core.hooksPath=", "add", "."])
        git(path, ["-c", "core.hooksPath=", "commit", "-m", "task events"])
        event = new_event("example", branch="main", task_id=None, payload={"main": True}, timezone="UTC")
        append_events(self.root / "maintenance/events.jsonl", self.root / ".project_hooks", [event])
        git(self.root, ["-c", "core.hooksPath=", "add", "."])
        git(self.root, ["-c", "core.hooksPath=", "commit", "-m", "main event"])
        before = (self.root / "maintenance/events.jsonl").read_bytes()
        git(self.root, ["-c", "core.hooksPath=", "merge", "--squash", task["branch"]])
        journal = self.root / "maintenance/events.jsonl"
        self.assertTrue(journal.read_bytes().startswith(before))
        events = load_events(journal)
        self.assertEqual(len(events), len({e["event_id"] for e in events}))

    def test_active_worktree_removal_is_refused_and_record_preserved(self):
        registry = self.activate()
        task = self.start()
        rejected = self.command(self.root, "worktree", "remove", task["task_id"], "--confirmed", success=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(registry.task(task["task_id"])["status"], "active")
        self.assertTrue(Path(task["worktree"]).is_dir())

    def test_resource_identity_survives_move_and_parallel_content_edit(self):
        old = "resources/theory/shared.md"
        (self.root / old).write_text("original\n", encoding="utf-8")
        event = new_event("catalog.item_upserted", branch="main", task_id=None,
                          payload={"item_id": "shared-resource", "kind": "theory", "title": "Shared", "path": old}, timezone="UTC")
        append_events(self.root / "maintenance/events.jsonl", self.root / ".project_hooks", [event])
        git(self.root, ["-c", "core.hooksPath=", "add", "."])
        git(self.root, ["-c", "core.hooksPath=", "commit", "-m", "resource baseline"])
        self.activate()
        first, second = self.start("alpha"), self.start("beta")
        left, right = Path(first["worktree"]), Path(second["worktree"])
        renamed = "resources/theory/renamed.md"
        (left / old).rename(left / renamed)
        self.command(left, "catalog", "update", "shared-resource", "--path", renamed)
        (right / old).write_text("other conclusion\n", encoding="utf-8")
        conflict = next(c for c in snapshot(self.root)["conflicts"] if c["object"] == "catalog:shared-resource")
        self.assertEqual(len(conflict["sources"]), 2)
        self.assertTrue(conflict["requires_user_decision"])

        chapter_event = new_event("stage.started", branch=first["branch"], task_id=first["task_id"],
                                  payload={"stage_id": "branch-chapter", "sequence": 1, "title": "Branch chapter",
                                           "goal": "Check evidence", "acceptance": ["Reviewed"]}, timezone="UTC")
        append_events(left / "maintenance/events.jsonl", left / ".project_hooks", [chapter_event])
        result = ProjectSearch(self.root, checkout_model(self.root, "main")).load()
        self.assertFalse(result["search_warnings"])
        resources = [item for item in result["search_index"] if item["record_id"] == "shared-resource"]
        self.assertEqual({item["detail"]["path"] for item in resources}, {old, renamed})
        shared = next(item for item in resources if item["detail"]["path"] == old)
        self.assertIn("main", shared["workspaces"])
        self.assertIn(second["branch"], shared["branches"])
        self.assertEqual(len(resources), 2)
        chapter = next(item for item in result["search_index"] if item["record_id"] == "branch-chapter")
        self.assertEqual(chapter["branches"], [first["branch"]])
        self.assertEqual(sum(item["record_id"] == first["task_id"] for item in result["search_index"]), 1)

    def test_unified_project_reuses_workflow_with_new_task_and_shared_hook(self):
        migrate_project(self.root)
        first = self.start()
        path = Path(first["worktree"])
        self.assertTrue(path.parent.samefile(self.root / ".worktrees"))
        self.assertFalse((path / "workflow-monitor.exe").exists())
        self.assertFalse(self.command(self.root, "workflow", "list")[0]["current_task"])
        self.assertEqual(self.command(self.root, "workflow", "show", first["workflow_id"])["task"]["task_id"],
                         first["task_id"])
        self.command(path, "end", "--result", "completed", "--note", "first", "--attempt-state", "negative",
                     "--evidence", "first evidence", "--conclusion", "first conclusion")
        git(path, ["add", "."])
        git(path, ["commit", "-m", "First exploration task"])
        second_id = "20261117_explicit_056"
        second = self.command(self.root, "start", second_id, "--workflow", first["workflow_id"], "--kind", "docs",
                              "--scope", "second", "--acceptance", "second", "--stage", "none",
                              "--without-stage-reason", "test")
        self.assertEqual(second["task_id"], second_id)
        self.assertEqual(second["worktree"], first["worktree"])
        self.assertEqual(second["branch"], first["branch"])
        self.assertTrue(self.command(path, "start", "--kind", "docs", "--scope", "duplicate",
                                     "--acceptance", "test", success=False).returncode)
        detail = workflow_snapshot(self.root, first["workflow_id"], first["task_id"])
        self.assertEqual({task["task_id"] for task in detail["history"]}, {first["task_id"], second_id})
        self.assertEqual(detail["task"]["note"], "first")
        self.assertFalse(detail["action_matrix"]["state"])
        sources = snapshot(self.root)["conflicts"]
        self.assertFalse(any(len({s["workflow_id"] for s in c["sources"]}) == 1 for c in sources))

    def test_migration_blocks_unfinished_then_preserves_dirty_worktree(self):
        registry = self.activate()
        started = self.start()
        old = Path(started["worktree"])
        self.assertTrue(plan_migration(self.root)["blockers"])
        self.command(old, "end", "--result", "completed", "--note", "finish", "--attempt-state", "negative",
                     "--evidence", "evidence", "--conclusion", "test")
        (old / "shared.txt").write_text("preserved", encoding="utf-8")
        (old / "untracked.txt").write_text("also preserved", encoding="utf-8")
        journal = (old / "maintenance/events.jsonl").read_bytes()
        before = verification_fingerprint(self.root)
        hook = old / ".githooks/pre-commit"
        original = hook.read_bytes()
        hook.write_bytes(original + b"\n# local custom validation\n")
        self.assertIn(str(hook), [item["path"] for item in plan_migration(self.root)["blockers"]])
        hook.write_bytes(original)
        preview = plan_migration(self.root)
        self.assertFalse(preview["blockers"])
        with mutation_lock(self.root / ".project_hooks", command="_apply-update"):
            result = migrate_project(self.root)
        self.assertEqual(result["status"], "completed")
        self.assertFalse(old.exists())
        new = Path(result["moves"][0]["destination"])
        self.assertEqual((new / "shared.txt").read_text(encoding="utf-8"), "preserved")
        self.assertEqual((new / "untracked.txt").read_text(encoding="utf-8"), "also preserved")
        self.assertEqual((new / "maintenance/events.jsonl").read_bytes(), journal)
        self.assertEqual(Path(registry.task(started["task_id"])["path"]), new)
        self.assertEqual(verification_fingerprint(self.root), before)

    def test_closed_exploration_retains_history_and_protects_ignored_outputs(self):
        migrate_project(self.root)
        started = self.start()
        path = Path(started["worktree"])
        self.command(path, "end", "--result", "completed", "--note", "archive result", "--attempt-state", "negative",
                     "--evidence", "durable evidence", "--conclusion", "test")
        git(path, ["add", "."])
        git(path, ["commit", "-m", "Save exploration evidence"])
        output_dir = path / "build"
        output_dir.mkdir()
        output = output_dir / "experiment-result.txt"
        output.write_text("important ignored output", encoding="utf-8")
        workflow_id = started["workflow_id"]
        preview = self.command(self.root, "workflow", "close", workflow_id, "--cleanup")
        self.assertIn("build/experiment-result.txt", preview["ignored"])
        self.assertTrue(preview["blockers"])
        output.unlink()
        closed = self.command(self.root, "workflow", "close", workflow_id, "--cleanup", "--confirmed")
        self.assertTrue(closed["removed"])
        detail = workflow_snapshot(self.root, workflow_id)
        self.assertFalse(detail["workspace_available"])
        self.assertEqual(detail["task"]["note"], "archive result")
        self.assertIn("durable evidence", detail["task"]["evidence"])
        result = ProjectSearch(self.root, checkout_model(self.root, "main")).load()
        self.assertFalse(result["search_warnings"])
        record = next(item for item in result["search_index"] if item["record_id"] == started["task_id"])
        self.assertEqual(record["archive_status_code"], "archived")
        self.assertIn("durable evidence", record["detail"]["evidence"])
        self.assertIn(closed["archive_branch"], record["branches"])

    def test_search_records_and_project_search_ignore_duplicate_attempt_started(self):
        model = checkout_model(self.root, "main")
        branch = "experiment/dup-attempt"
        first_started = {**new_event(
            "attempt.started", branch=branch, task_id="t-1",
            payload={"attempt_id": "att-dup-1", "track": "experiment", "topic": "dup",
                     "base_commit": "abc", "goal": "Initial goal", "acceptance": ["done"]},
            timezone="UTC",
        ), "occurred_at": "2026-01-01 00:00:01"}
        second_started = {**new_event(
            "attempt.started", branch=branch, task_id="t-2",
            payload={"attempt_id": "att-dup-2", "track": "experiment", "topic": "dup",
                     "base_commit": "abc", "goal": "Duplicate goal", "acceptance": ["done"]},
            timezone="UTC",
        ), "occurred_at": "2026-01-01 00:00:02"}
        updated = {**new_event(
            "attempt.updated", branch=branch, task_id="t-1",
            payload={"attempt_id": "att-dup-1", "conclusion": "Updated conclusion", "evidence": ["ev-1"]},
            timezone="UTC",
        ), "occurred_at": "2026-01-01 00:00:03"}
        changed = {**new_event(
            "attempt.state_changed", branch=branch, task_id="t-1",
            payload={"attempt_id": "att-dup-1", "state": "validated"},
            timezone="UTC",
        ), "occurred_at": "2026-01-01 00:00:04"}
        records = search_records(model, [first_started, second_started, updated, changed])
        explorations = [r for r in records if r["kind"] == "exploration"]
        self.assertEqual(len(explorations), 1)
        self.assertEqual(explorations[0]["title"], "Initial goal")
        self.assertEqual(explorations[0]["summary"], "validated")
        self.assertEqual(explorations[0]["detail"]["evidence"], ["ev-1"])

        # Also verify ProjectSearch.load() handles a legacy branch journal with duplicate attempt.started.
        registry = self.activate()
        branch_dir = Path(self.temp.name) / "dup-wt"
        git(self.root, ["worktree", "add", "-b", branch, str(branch_dir)])
        journal_file = branch_dir / "maintenance/events.jsonl"
        existing_text = journal_file.read_text(encoding="utf-8")
        extra_lines = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in (first_started, second_started, updated, changed))
        journal_file.write_text(existing_text + ("\n" if existing_text and not existing_text.endswith("\n") else "") + extra_lines, encoding="utf-8")
        git(branch_dir, ["-c", "core.hooksPath=", "add", "maintenance/events.jsonl"])
        git(branch_dir, ["-c", "core.hooksPath=", "commit", "-m", "duplicate attempt events"])
        git(self.root, ["worktree", "remove", "--force", str(branch_dir)])
        with registry.transaction() as conn:
            conn.execute(
                "INSERT INTO workflows (workflow_id, topic, track, branch, path, status, archive_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("wf-dup", "dup", "experiment", branch, None, "archived", branch),
            )
        result = ProjectSearch(self.root, checkout_model(self.root, "main")).load(force=True)
        self.assertEqual(result["search_warnings"], [])
        matched = [r for r in result["search_index"] if r["kind"] == "exploration" and branch in r["branches"]]
        self.assertTrue(matched)
        self.assertEqual(matched[0]["title"], "Initial goal")
        self.assertEqual(matched[0]["merge_status_code"], "pending_merge")

    def test_project_search_skips_missing_historical_branch_ref_but_warns_on_live_journal_error(self):
        registry = self.activate()
        purged_branch = "experiment/purged-history"
        with registry.transaction() as conn:
            conn.execute(
                "INSERT INTO workflows (workflow_id, topic, track, branch, path, status, archive_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("wf-purged", "purged-history", "experiment", purged_branch, None, "archived", None),
            )
        search = ProjectSearch(self.root, checkout_model(self.root, "main"))
        loaded = search.load(force=True)
        self.assertEqual(loaded["search_warnings"], [])

        # If a live journal exists and reading it raises OSError, ProjectSearch.load() must still warn.
        with patch("project_hooks.infrastructure.system.project_search.load_events", side_effect=OSError("disk error")):
            failed = search.load(force=True)
        self.assertEqual(len(failed["search_warnings"]), 1)
        self.assertIn("disk error", failed["search_warnings"][0]["message"])

        # If a branch ref actually exists in Git without a journal file, events() must still raise.
        empty_tree_proc = subprocess.run(
            ["git", "hash-object", "-t", "tree", "--stdin"],
            cwd=self.root, input=b"", capture_output=True, check=True,
        )
        empty_commit = git(self.root, ["commit-tree", empty_tree_proc.stdout.decode().strip(), "-m", "empty"]).stdout.strip()
        existing_branch = "experiment/existing-without-journal"
        git(self.root, ["update-ref", f"refs/heads/{existing_branch}", empty_commit])
        with registry.transaction() as conn:
            conn.execute(
                "INSERT INTO workflows (workflow_id, topic, track, branch, path, status, archive_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("wf-existing", "existing", "experiment", existing_branch, None, "archived", None),
            )
        ref_warning = search.load(force=True)
        self.assertEqual([w["branch"] for w in ref_warning["search_warnings"]], [existing_branch])
        self.assertIn("无法读取保存的分支审计记录", ref_warning["search_warnings"][0]["message"])

    def test_dashboard_views_workspaces_includes_per_workflow_lifecycle_for_main_and_explorations(self):
        migrate_project(self.root)
        # Complete a task on main so main becomes idle with has_completed=True.
        self.command(self.root, "start", "--kind", "docs", "--scope", "main baseline", "--acceptance", "done", "--git-commit", "never")
        self.command(self.root, "end", "--result", "completed", "--note", "main done")

        # Start an open exploration worktree and report progress on it.
        alpha = self.start("alpha")
        self.command(Path(alpha["worktree"]), "report", "--current-step", "alpha checkpoint")

        # Start and close another exploration worktree so it is archived.
        beta = self.start("beta")
        beta_path = Path(beta["worktree"])
        self.command(beta_path, "end", "--result", "completed", "--note", "beta done",
                     "--attempt-state", "negative", "--evidence", "ev", "--conclusion", "neg")
        git(beta_path, ["add", "."])
        git(beta_path, ["commit", "-m", "close beta"])
        self.command(self.root, "workflow", "close", beta["workflow_id"], "--cleanup", "--confirmed")

        model = checkout_model(self.root, "main")
        views = DashboardViews(self.root, model, ProjectSearch(self.root, model), lambda: {})
        payload = views.load("workspaces", force=True)
        by_id = {wf["workflow_id"]: wf for wf in payload["project_monitor"]["workflows"]}

        main_wf = by_id["main"]
        self.assertEqual(main_wf["lifecycle_step"], {"key": "idle", "label": "空闲", "index": 0, "needs_recovery": False})
        self.assertIsNone(main_wf["task_id"])
        self.assertTrue(main_wf["has_completed"])

        alpha_wf = by_id[alpha["workflow_id"]]
        self.assertEqual(alpha_wf["task_id"], alpha["task_id"])
        self.assertEqual(alpha_wf["current_step"], "alpha checkpoint")
        self.assertFalse(alpha_wf["has_completed"])
        self.assertEqual(alpha_wf["lifecycle_step"], {"key": "progress-recorded", "label": "进展已记录", "index": 3, "needs_recovery": False})

        beta_wf = by_id[beta["workflow_id"]]
        self.assertEqual(beta_wf["status"], "archived")
        self.assertIsNone(beta_wf["lifecycle_step"])
        self.assertIsNone(beta_wf["task_id"])
        self.assertIsNone(beta_wf["current_step"])
        self.assertFalse(beta_wf["has_completed"])

    def test_deleted_branch_merged_legacy_workflow_projection_closure_and_registration(self):
        from project_hooks.infrastructure.system.multi_worktree import register_legacy_workflows
        from project_hooks.infrastructure.git.worktrees import list_worktrees

        registry = self.activate()
        legacy_id = "20261123_dashboard_001"
        legacy_branch = "experiment/ci-path-equivalence"
        base_commit = git(self.root, ["rev-parse", "HEAD"]).stdout.strip()
        legacy_events = [
            new_event("attempt.started", branch=legacy_branch, task_id="20261123_dashboard_001",
                      payload={"attempt_id": legacy_id, "track": "experiment", "topic": "ci-path-equivalence",
                               "base_commit": base_commit, "goal": "Legacy merged experiment",
                               "acceptance": ["pass"]}, timezone="UTC"),
            new_event("attempt.state_changed", branch=legacy_branch, task_id="20261123_dashboard_001",
                      payload={"attempt_id": legacy_id, "state": "validated", "archive_branch": None},
                      timezone="UTC"),
            new_event("exploration.recorded", branch=legacy_branch, task_id="20261123_dashboard_001",
                      payload={"exploration_id": legacy_branch, "attempt_id": legacy_id,
                               "branch": legacy_branch, "result": "validated",
                               "disposition_ref": "squashed"}, timezone="UTC"),
        ]
        append_events(self.root / "maintenance/events.jsonl", self.root / ".project_hooks", legacy_events)
        registry.import_events(self.root, legacy_events)
        with registry.transaction() as conn:
            conn.execute(
                "INSERT INTO workflows (workflow_id, branch, track, topic, path, status, archive_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (legacy_id, legacy_branch, "experiment", "ci-path-equivalence", None, "open", None),
            )

        # Also create an active open exploration so workspace_summary distinguishes real open vs orphaned legacy.
        alpha = self.start("alpha")

        model = checkout_model(self.root, "main")
        views = DashboardViews(self.root, model, ProjectSearch(self.root, model), lambda: {})

        ws = views.load("workspaces", force=True)["project_monitor"]["workflows"]
        by_id = {wf["workflow_id"]: wf for wf in ws}
        legacy_ws = by_id[legacy_id]
        self.assertEqual(legacy_ws["status"], "archived")
        self.assertIsNone(legacy_ws["lifecycle_step"])
        self.assertEqual(legacy_ws["issues"], [])
        self.assertIsNone(legacy_ws["dirty"])
        self.assertIsNone(legacy_ws["current_step"])
        self.assertFalse(legacy_ws["has_completed"])

        overview = views.load("overview", force=True)
        self.assertEqual(overview["workspace_summary"], {"open_count": 2, "active_task_count": 1})
        merge_candidates = [item for item in overview["overview_signals"]["pending_decisions"]
                            if item["kind"] == "merge_candidate"]
        self.assertEqual(merge_candidates, [])

        # workflow close --confirmed succeeds without "缺少可保存的分支提交".
        closed = self.command(self.root, "workflow", "close", legacy_id, "--confirmed")
        self.assertEqual(closed["status"], "archived")
        self.assertEqual(closed["commit"], "")
        self.assertIsNone(closed["archive_branch"])
        self.assertEqual(closed["verdict"], "validated")
        self.assertEqual(closed["integration"], {"state": "merged", "evidence": "journal"})
        self.assertEqual(registry.workflow(legacy_id)["status"], "archived")

        # Overview reload after archive still works cleanly (store.py does not fail on attempt.archived).
        overview_after = views.load("overview", force=True)
        self.assertEqual(overview_after["workspace_summary"], {"open_count": 2, "active_task_count": 1})

        # register_legacy_workflows() registers deleted-branch legacy rows as archived directly.
        with registry.transaction() as conn:
            conn.execute("DELETE FROM workflows WHERE workflow_id=?", (legacy_id,))
        register_legacy_workflows(registry, self.root, list_worktrees(self.root))
        self.assertEqual(registry.workflow(legacy_id)["status"], "archived")

    def test_deleted_branch_safety_preserved_for_unmerged_and_missing_path_workflows(self):
        registry = self.activate()
        unmerged_id = "20261123_unmerged_001"
        unmerged_branch = "experiment/unmerged-deleted"
        with registry.transaction() as conn:
            conn.execute(
                "INSERT INTO workflows (workflow_id, branch, track, topic, path, status, archive_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (unmerged_id, unmerged_branch, "experiment", "unmerged-deleted", None, "open", None),
            )
        rejected = self.command(self.root, "workflow", "close", unmerged_id, "--confirmed", success=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("缺少可保存的分支提交", rejected.stderr)
        self.assertEqual(registry.workflow(unmerged_id)["status"], "open")

        missing_path_id = "20261123_missing_001"
        missing_branch = "experiment/missing-path"
        missing_dir = self.root / ".worktrees" / "does-not-exist"
        with registry.transaction() as conn:
            conn.execute(
                "INSERT INTO workflows (workflow_id, branch, track, topic, path, status, archive_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (missing_path_id, missing_branch, "experiment", "missing-path", str(missing_dir), "open", None),
            )
        model = checkout_model(self.root, "main")
        views = DashboardViews(self.root, model, ProjectSearch(self.root, model), lambda: {})
        by_id = {wf["workflow_id"]: wf for wf in views.load("workspaces", force=True)["project_monitor"]["workflows"]}
        self.assertEqual(by_id[missing_path_id]["status"], "open")
        self.assertIn("路径失效", by_id[missing_path_id]["issues"])

    def test_cli_query_commands_default_compact_and_preserve_full(self):
        migrate_project(self.root)
        started = self.start(topic="compact-query")
        worktree_path = Path(started["worktree"])
        wf_id = started["workflow_id"]
        self.command(worktree_path, "end", "--result", "completed", "--note", "done", "--attempt-state", "negative")
        git(worktree_path, ["add", "."])
        git(worktree_path, ["commit", "-m", "done compact-query"])
        closed = self.command(self.root, "workflow", "close", wf_id, "--cleanup", "--confirmed")
        self.assertEqual(closed["status"], "archived")

        # Default workflow list excludes archived workflows; --full returns all.
        compact_list = self.command(self.root, "workflow", "list")
        self.assertFalse(any(item["workflow_id"] == wf_id for item in compact_list))
        full_list = self.command(self.root, "workflow", "list", "--full")
        self.assertTrue(any(item["workflow_id"] == wf_id and item["status"] == "archived" for item in full_list))

        # Default status --all excludes completed/archived tasks; --full includes full tasks/conflicts.
        compact_status = self.command(self.root, "status", "--all")
        self.assertEqual(compact_status["tasks"], [])
        self.assertEqual(compact_status["pending_conflicts_count"], 0)
        self.assertNotIn("pending_conflicts", compact_status)
        full_status = self.command(self.root, "status", "--all", "--full")
        self.assertTrue(any(t["task_id"] == started["task_id"] for t in full_status["tasks"]))
        self.assertIn("conflicts", full_status)

        # Default workflow show returns compact summary without closure_json; --full returns full snapshot.
        compact_show = self.command(self.root, "workflow", "show", wf_id)
        self.assertNotIn("closure_json", compact_show["workflow"])
        self.assertIn("recent_history", compact_show)
        full_show = self.command(self.root, "workflow", "show", wf_id, "--full")
        self.assertIn("history", full_show)
        self.assertIn("context", full_show)

        # Default version keeps template_hashes; version --compact omits template_hashes cleanly on one line.
        plain_ver = self.command(self.root, "version")
        self.assertIn("template_hashes", plain_ver)
        compact_ver_proc = invoke_workflow(self.root, ["version", "--compact"])
        self.assertEqual(compact_ver_proc.returncode, 0, compact_ver_proc.stderr)
        self.assertEqual(len(compact_ver_proc.stdout.strip().splitlines()), 1)
        compact_ver = json.loads(compact_ver_proc.stdout)
        self.assertIn("application_version", compact_ver)
        self.assertNotIn("template_hashes", compact_ver)

    def test_interrupted_stable_start_can_recover_without_deadlock_or_abandon_cleanly(self):
        registry = self.activate()
        base = git(self.root, ["rev-parse", "main"]).stdout.strip()

        first = registry.reserve(self.root, "20261127", track="stable")
        registry.prepare(
            first["task_id"],
            [
                "start",
                first["task_id"],
                "--kind",
                "docs",
                "--scope",
                "recover interrupted start",
                "--acceptance",
                "done",
                "--track",
                "stable",
                "--git-commit",
                "never",
            ],
            base,
        )
        recovered = self.command(self.root, "task", "recover")
        self.assertEqual(recovered["task_id"], first["task_id"])
        self.assertTrue(recovered["recovered"])
        self.assertEqual(registry.task(first["task_id"])["status"], "active")
        self.command(self.root, "end", "--result", "completed", "--note", "recovered ok")
        self.assertEqual(registry.task(first["task_id"])["status"], "completed")

        second = registry.reserve(self.root, "20261127", track="stable")
        registry.prepare(
            second["task_id"],
            [
                "start",
                second["task_id"],
                "--kind",
                "docs",
                "--scope",
                "abandon interrupted start",
                "--acceptance",
                "done",
                "--track",
                "stable",
                "--git-commit",
                "never",
            ],
            base,
        )
        abandoned = self.command(self.root, "task", "abandon", "--reason", "hang before sidecar")
        self.assertEqual(abandoned["task_id"], second["task_id"])
        self.assertEqual(abandoned["state"], "abandoned")
        self.assertEqual(abandoned["pending_events"], 0)
        self.assertEqual(registry.task(second["task_id"])["status"], "abandoned")

        resumed = self.command(
            self.root,
            "start",
            "--kind",
            "docs",
            "--scope",
            "after abandon",
            "--acceptance",
            "done",
            "--track",
            "stable",
            "--git-commit",
            "never",
        )
        self.assertEqual(registry.task(resumed["task_id"])["status"], "active")

    def test_concurrent_stable_start_fails_fast_with_conflict_and_no_hang(self):
        migrate_project(self.root)
        args = ["start", "--track", "stable", "--kind", "docs", "--scope", "concurrent stable",
                "--acceptance", "done", "--git-commit", "never", "--compact"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: invoke_workflow(self.root, args, timeout=20), range(2)))
        succeeded = [r for r in results if r.returncode == 0]
        failed = [r for r in results if r.returncode != 0]
        self.assertEqual(len(succeeded), 1, results)
        self.assertEqual(len(failed), 1, results)
        payload = json.loads(failed[0].stderr)
        self.assertIn(payload["code"], {"PH-C200", "PH-W100"})
        self.assertEqual(payload["saved"], "not-started")
        if payload["code"] == "PH-C200":
            self.assertTrue(payload.get("blocking_task", {}).get("task_id"))

    def test_concurrent_same_workflow_start_fails_fast_with_conflict(self):
        migrate_project(self.root)
        first = self.start("wf-race")
        wt = Path(first["worktree"])
        self.command(wt, "end", "--result", "completed", "--note", "done", "--attempt-state", "negative",
                     "--evidence", "ev", "--conclusion", "neg")
        args = ["start", "--workflow", first["workflow_id"], "--kind", "docs", "--scope", "second",
                "--acceptance", "done", "--stage", "none", "--without-stage-reason", "test",
                "--git-commit", "never", "--compact"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: invoke_workflow(self.root, args, timeout=20), range(2)))
        succeeded = [r for r in results if r.returncode == 0]
        failed = [r for r in results if r.returncode != 0]
        self.assertEqual(len(succeeded), 1, results)
        self.assertEqual(len(failed), 1, results)
        payload = json.loads(failed[0].stderr)
        self.assertIn(payload["code"], {"PH-C200", "PH-W100"})
        self.assertEqual(payload["saved"], "not-started")
        if payload["code"] == "PH-C200":
            self.assertTrue(payload.get("blocking_task", {}).get("task_id"))

    def test_stable_start_under_held_local_lock_releases_reservation_cleanly(self):
        registry = self.activate()
        with mutation_lock(self.root / ".project_hooks", command="other-writer", timeout=1):
            rejected = invoke_workflow(
                self.root,
                ["start", "--track", "stable", "--kind", "docs", "--scope", "locked",
                 "--acceptance", "done", "--git-commit", "never", "--compact"],
                timeout=15,
            )
        self.assertNotEqual(rejected.returncode, 0)
        payload = json.loads(rejected.stderr)
        self.assertEqual(payload["code"], "PH-W100")
        self.assertEqual(payload["lock_owner"]["command"], "other-writer")
        self.assertIsNone(registry.active(self.root))
        self.assertEqual(registry.tasks(), [])

    def test_occupied_stable_start_skips_shared_lock_wait_and_fails_immediately(self):
        self.activate()
        started = self.command(self.root, "start", "--track", "stable", "--kind", "docs",
                               "--scope", "active stable", "--acceptance", "done", "--git-commit", "never")
        shared_dir = repository_context(self.root).shared_dir
        with mutation_lock(shared_dir, command="long-shared-op", timeout=1):
            t0 = time.monotonic()
            rejected = invoke_workflow(
                self.root,
                ["start", "--track", "stable", "--kind", "docs", "--scope", "second stable",
                 "--acceptance", "done", "--git-commit", "never", "--compact"],
                timeout=15,
            )
            elapsed = time.monotonic() - t0
        self.assertNotEqual(rejected.returncode, 0)
        self.assertLess(elapsed, 4.0)
        payload = json.loads(rejected.stderr)
        self.assertEqual(payload["code"], "PH-C200")
        self.assertEqual(payload["blocking_task"]["task_id"], started["task_id"])
        self.assertEqual(payload["saved"], "not-started")

    def test_exploration_start_timeout_raises_registry_error_without_hanging(self):
        from types import SimpleNamespace
        from project_hooks.infrastructure.system import multi_worktree as mw

        self.activate()
        args = SimpleNamespace(
            task_id=None, workflow=None, predecessor=None, track="experiment", topic="timeout-topic",
            stage="none", without_stage_reason="test", new_stage=None, previous_stage=None,
            kind="docs", scope="timeout", acceptance=["done"],
        )
        raw = ["start", "--track", "experiment", "--topic", "timeout-topic", "--kind", "docs",
               "--scope", "timeout", "--acceptance", "done", "--stage", "none",
               "--without-stage-reason", "test", "--git-commit", "never"]
        with patch("project_hooks.infrastructure.system.multi_worktree.prepare_checkout"):
            with patch(
                "project_hooks.infrastructure.system.multi_worktree.invoke_workflow",
                side_effect=subprocess.TimeoutExpired(cmd="workflow-monitor", timeout=120),
            ):
                with self.assertRaises(RegistryError) as ctx:
                    mw.start(self.root, args, raw)
                self.assertIn("超时", str(ctx.exception))

    def test_cleanup_ignores_disposable_caches_but_still_blocks_protected_ignored_outputs(self):
        migrate_project(self.root)
        started = self.start("cache-check")
        path = Path(started["worktree"])
        gitignore = path / ".gitignore"
        gitignore.write_text(gitignore.read_text(encoding="utf-8") + "\noutputs/\n", encoding="utf-8")
        self.command(path, "end", "--result", "completed", "--note", "done", "--attempt-state", "negative",
                     "--evidence", "cache test", "--conclusion", "neg")
        git(path, ["add", "."])
        git(path, ["commit", "-m", "Commit exploration with custom gitignore"])

        disposable_files = [
            "__pycache__/mod.pyc",
            "sub/extra.pyc",
            ".pytest_cache/v/cache/nodeids",
            ".coverage",
            ".coverage.1234",
            "workflow-monitor.exe",
        ]
        for rel in disposable_files:
            target = path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"cache")

        wf_id = started["workflow_id"]
        preview = self.command(self.root, "workflow", "close", wf_id, "--cleanup")
        self.assertEqual(preview["ignored"], [])
        self.assertEqual(preview["blockers"], [])
        for rel in disposable_files:
            self.assertIn(rel, preview["disposable_ignored"])

        protected_files = ["dist/workflow-monitor.exe", "outputs/result.csv"]
        for rel in protected_files:
            target = path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("important output\n", encoding="utf-8")

        blocked_preview = self.command(self.root, "workflow", "close", wf_id, "--cleanup")
        self.assertEqual(sorted(blocked_preview["ignored"]), protected_files)
        self.assertIn("先保存已修改、未跟踪或被忽略的工作成果", blocked_preview["blockers"])
        rejected = self.command(self.root, "workflow", "close", wf_id, "--cleanup", "--confirmed", success=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertTrue(path.is_dir())

        for rel in protected_files:
            (path / rel).unlink()

        closed = self.command(self.root, "workflow", "close", wf_id, "--cleanup", "--confirmed")
        self.assertEqual(closed["status"], "archived")
        self.assertTrue(closed["removed"])
        self.assertFalse(path.exists())

    def test_archive_validated_cleanup_preview_confirmed_and_post_archive_idempotency(self):
        migrate_project(self.root)
        registry = registry_for(self.root)

        # Scenario A: one-step preview (no active stable task) -> confirmed archive + cleanup.
        alpha = self.start("validated-one-step")
        alpha_path = Path(alpha["worktree"])
        self.command(alpha_path, "end", "--result", "completed", "--note", "validated alpha",
                     "--attempt-state", "validated", "--evidence", "all checks green", "--conclusion", "ready")
        git(alpha_path, ["add", "."])
        git(alpha_path, ["commit", "-m", "Validated alpha"])

        git(self.root, ["-c", "core.hooksPath=", "merge", "--squash", alpha["branch"]])
        git(self.root, ["-c", "core.hooksPath=", "commit", "-m", "Squash merge alpha"])

        for rel in ("__pycache__/x.pyc", ".pytest_cache/v/cache/nodeids"):
            target = alpha_path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("cache\n", encoding="utf-8")

        preview = self.command(self.root, "exploration", "archive-validated", alpha["branch"], "--cleanup")
        self.assertTrue(preview["confirmation_required"])
        self.assertTrue(preview["cleanup"])
        self.assertEqual(preview["ignored"], [])
        self.assertEqual(preview["blockers"], [])
        self.assertIn("__pycache__/x.pyc", preview["disposable_ignored"])
        self.assertTrue(alpha_path.is_dir())
        self.assertEqual(git(self.root, ["show-ref", "--verify", "--quiet", f"refs/heads/{alpha['branch']}"], check=False).returncode, 0)

        unstarted = self.command(
            self.root, "exploration", "archive-validated", alpha["branch"], "--cleanup", "--confirmed",
            success=False,
        )
        self.assertNotEqual(unstarted.returncode, 0)
        self.assertTrue(alpha_path.is_dir())

        self.command(self.root, "start", "--track", "stable", "--kind", "docs", "--scope", "archive alpha",
                     "--acceptance", "done", "--git-commit", "never")
        archived = self.command(
            self.root, "exploration", "archive-validated", alpha["branch"], "--cleanup", "--confirmed",
        )
        self.assertEqual(archived["status"], "archived")
        self.assertTrue(archived["cleanup"])
        self.assertTrue(archived["removed"])
        self.assertFalse(alpha_path.exists())
        self.assertEqual(
            git(self.root, ["show-ref", "--verify", "--quiet", f"refs/heads/archive/{alpha['branch']}"], check=False).returncode,
            0,
        )
        self.assertNotEqual(
            git(self.root, ["show-ref", "--verify", "--quiet", f"refs/heads/{alpha['branch']}"], check=False).returncode,
            0,
        )
        self.command(self.root, "end", "--result", "completed", "--note", "archived alpha")
        git(self.root, ["-c", "core.hooksPath=", "add", "."])
        git(self.root, ["-c", "core.hooksPath=", "commit", "-m", "Record alpha archival"])

        # Scenario B: archive without --cleanup first, then clean up leftover worktree idempotently.
        beta = self.start("validated-two-step")
        beta_path = Path(beta["worktree"])
        self.command(beta_path, "end", "--result", "completed", "--note", "validated beta",
                     "--attempt-state", "validated", "--evidence", "verified", "--conclusion", "ready")
        git(beta_path, ["add", "."])
        git(beta_path, ["commit", "-m", "Validated beta"])

        git(self.root, ["-c", "core.hooksPath=", "merge", "--squash", beta["branch"]])
        git(self.root, ["-c", "core.hooksPath=", "commit", "-m", "Squash merge beta"])

        self.command(self.root, "start", "--track", "stable", "--kind", "docs", "--scope", "archive beta",
                     "--acceptance", "done", "--git-commit", "never")
        first_archive = self.command(self.root, "exploration", "archive-validated", beta["branch"])
        self.assertEqual(first_archive["status"], "archived")
        self.assertFalse(first_archive["cleanup"])
        self.assertFalse(first_archive["removed"])
        self.assertTrue(beta_path.is_dir())

        (beta_path / ".coverage").write_text("cov\n", encoding="utf-8")
        second_cleanup = self.command(
            self.root, "exploration", "archive-validated", beta["branch"], "--cleanup", "--confirmed",
        )
        self.assertEqual(second_cleanup["status"], "archived")
        self.assertTrue(second_cleanup["cleanup"])
        self.assertTrue(second_cleanup["removed"])
        self.assertFalse(beta_path.exists())
        beta_row = registry.workflow(beta["workflow_id"])
        self.assertIsNone(beta_row["path"])
        self.assertTrue(json.loads(beta_row["closure_json"])["cleanup"])
        beta_archive_events = [
            event for event in load_events(self.root / "maintenance/events.jsonl")
            if event["event_type"] == "attempt.archived"
            and event["payload"].get("attempt_id") == beta["workflow_id"]
        ]
        self.assertEqual(len(beta_archive_events), 1)

        # Scenario C: archive-validated rejects non-validated unified workflows.
        gamma = self.start("negative-reject")
        gamma_path = Path(gamma["worktree"])
        self.command(gamma_path, "end", "--result", "completed", "--note", "neg",
                     "--attempt-state", "negative", "--evidence", "disproved", "--conclusion", "no")
        git(gamma_path, ["add", "."])
        git(gamma_path, ["commit", "-m", "Negative gamma"])

        rejected_preview = self.command(
            self.root, "exploration", "archive-validated", gamma["branch"], "--cleanup", success=False,
        )
        self.assertNotEqual(rejected_preview.returncode, 0)
        self.assertIn("validated", rejected_preview.stderr)

        rejected_archive = self.command(
            self.root, "exploration", "archive-validated", gamma["branch"], success=False,
        )
        self.assertNotEqual(rejected_archive.returncode, 0)
        self.assertIn("validated", rejected_archive.stderr)
        self.assertEqual(registry.workflow(gamma["workflow_id"])["status"], "open")

    def test_archive_validated_cleanup_rejected_in_non_unified_mode(self):
        self.activate()
        rejected = self.command(
            self.root, "exploration", "archive-validated", "experiment/non-unified", "--cleanup",
            success=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("仅统一工作流模式支持 --cleanup", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
