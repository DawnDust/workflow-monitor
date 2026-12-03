import json
import subprocess
import unittest
from tests.integration.persistence import test_reporting as support


class ReviewIntegrationTests(unittest.TestCase):
    setUp = support.ReportingTests.setUp
    tearDown = support.ReportingTests.tearDown
    hooks = support.ReportingTests.hooks
    git = support.ReportingTests.git
    submit = support.ReportingTests.submit
    events = support.ReportingTests.events
    begin = support.ReportingTests.begin
    configure_runner = support.ReportingTests.configure_runner

    @classmethod
    def setUpClass(cls):
        support.ReportingTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        support.ReportingTests.tearDownClass.__func__(cls)
    def create_stage(self):
        self.hooks("install")
        self.begin(track="stable")
        self.hooks("stage", "start", "chapter", "--title", "Chapter", "--goal", "Question", "--acceptance", "Evidence")

    def test_initialize_directory_without_existing_configuration(self):
        fresh = self.root.parent / "fresh"
        fresh.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=fresh, check=True, capture_output=True)
        result = self.hooks("init", str(fresh), check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        workflow_cfg = fresh / ".workflow-monitor/workflow.json"
        self.assertTrue(workflow_cfg.is_file())
        self.assertEqual(json.loads(workflow_cfg.read_text(encoding="utf-8"))["review_interval_days"], 0)
        self.assertTrue((fresh / ".agents/plugins/workflow-monitor/plugin.json").is_file())

    def show_review(self):
        return json.loads(self.hooks("review", "show", "stage:chapter").stdout)

    def test_review_only_batch_and_idempotence(self):
        self.create_stage()
        item = self.show_review()
        data = dict(reviews=[dict(token=item["token"], result="reviewed-no-change")])
        self.submit("report", data)
        coverage = [e for e in self.events() if e["event_type"] == "review.coverage_completed"]
        self.assertEqual(len(coverage), 1)
        reviewed_at = json.loads(self.hooks("context", "--format", "json").stdout)["review_summary"]["last_overall_reviewed_at"]
        self.assertEqual(reviewed_at, coverage[0]["occurred_at"])
        count = len(self.events())
        self.submit("report", data)
        self.assertEqual(len(self.events()), count)
        self.assertFalse(self.show_review()["pending"])
        self.hooks("stage", "update", "chapter", "--summary", "New information")
        summary = json.loads(self.hooks("context", "--format", "json").stdout)["review_summary"]
        self.assertEqual(summary["last_overall_reviewed_at"], reviewed_at)
        self.assertEqual(summary["status"], "review_suggested")

    def test_new_change_between_read_and_report_requires_refresh(self):
        self.create_stage()
        token = self.show_review()["token"]
        self.hooks("stage", "update", "chapter", "--summary", "New information")
        result = self.submit("report", dict(reviews=[dict(token=token, result="reviewed-no-change")]), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.show_review()["pending"])

    def test_deferred_does_not_count_as_review(self):
        self.create_stage()
        token = self.show_review()["token"]
        self.submit("report", dict(reviews=[dict(token=token, result="deferred", reason="Later")]))
        item = self.show_review()
        self.assertTrue(item["deferred"])
        self.assertIsNone(item["last_reviewed_at"])

    def test_check_only_without_completion_fields(self):
        self.hooks("install")
        self.begin()
        before = self.events()
        self.hooks("end", "--check-only", "--compact")
        self.assertEqual(before, self.events())
        failed = self.hooks("end", "--result", "blocked", "--compact", check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(json.loads(failed.stderr)["saved"], "no-new-events")
        finished = self.hooks("end", "--compact")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual(json.loads(finished.stdout)["result"], "completed")

    def test_invalid_review_is_atomic_with_progress(self):
        self.create_stage()
        before = self.events()
        failed = self.submit("report", dict(current_step="new", reviews=[dict(token="bad", result="deferred")]), check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(before, self.events())
        self.assertEqual(json.loads(failed.stderr)["saved"], "no-new-events")

    def test_compact_failure_reports_saved_checkpoint_and_logs(self):
        self.hooks("install")
        self.configure_runner()
        self.begin()
        (self.root / "project_hooks/new.py").write_text("x=1", encoding="utf-8")
        (self.root / ".project_hooks/fail").touch()
        failed = self.submit("end", dict(result="completed", note="implemented"), check=False)
        # Test progress is printed before the final single-line JSON receipt on stderr.
        json_line = [line for line in failed.stderr.splitlines() if line.startswith("{")][-1]
        receipt = json.loads(json_line)
        self.assertEqual(receipt["saved"], "yes")
        self.assertTrue(receipt["last_checkpoint"])
        self.assertTrue(receipt["logs"])

    def test_deferred_repeat_does_not_add_events(self):
        self.create_stage()
        data = dict(reviews=[dict(token=self.show_review()["token"], result="deferred", reason="Later")])
        self.submit("report", data)
        before = self.events()
        self.submit("report", data)
        self.assertEqual(before, self.events())

    def test_existing_stage_review_end_is_recorded_once_and_fresh(self):
        self.hooks("install")
        self.git("add", ".")
        self.git("commit", "-m", "installed", check=False)
        self.begin(track="experiment", topic="chapter", stage="new",
                   new_stage=dict(title="Chapter", goal="Question", acceptance=["Evidence"]))
        self.submit("end", dict(result="completed", note="done", attempt_state="negative",
                                conclusion="not supported", evidence=["measurement"], stage_review="updated"))
        self.assertFalse(self.show_review()["pending"])
        self.assertEqual(len([e for e in self.events() if e["event_type"] == "review.recorded"]), 1)
        self.assertEqual(len([e for e in self.events() if e["event_type"] == "review.coverage_completed"]), 1)
        self.assertEqual(self.events()[-1]["event_type"], "task.finished")

    def test_resource_changes_sparks_and_original_gate(self):
        self.hooks("install")
        self.begin()
        (self.root / "resources/sparks/idea.md").write_text("idea", encoding="utf-8")
        (self.root / "program").mkdir(exist_ok=True)
        (self.root / "program/run.py").write_text("print('freeform')", encoding="utf-8")
        (self.root / "resources/analysis").mkdir()
        (self.root / "resources/analysis/legacy.py").write_text("print('legacy')", encoding="utf-8")
        path = self.root / "resources/theory/proof.md"
        path.write_text("proof", encoding="utf-8")
        listing = json.loads(self.hooks("review", "list", "--all").stdout)["items"]
        self.assertTrue(any(i["object"] == "path:resources/theory/proof.md" for i in listing))
        self.assertFalse(any("idea.md" in i["object"] for i in listing))
        self.assertFalse(any("run.py" in i["object"] or "legacy.py" in i["object"] for i in listing))
        item = json.loads(self.hooks("review", "show", "path:resources/theory/proof.md").stdout)
        self.submit("report", dict(reviews=[dict(token=item["token"], result="deferred", reason="Later")]))
        self.assertNotEqual(self.hooks("check", check=False).returncode, 0)

    def test_review_list_categories_and_filter(self):
        self.create_stage()
        listing = json.loads(self.hooks("review", "list", "--all").stdout)["items"]
        stage = next(item for item in listing if item["object"] == "stage:chapter")
        self.assertEqual(stage["review_kind"], "stage")
        filtered = json.loads(self.hooks("review", "list", "--all", "--kind", "stage").stdout)["items"]
        self.assertTrue(filtered)
        self.assertTrue(all(item["review_kind"] == "stage" for item in filtered))

    def test_default_show_is_bounded_and_full_is_explicit(self):
        self.create_stage()
        brief = self.show_review()
        full = json.loads(self.hooks("review", "show", "stage:chapter", "--full").stdout)
        self.assertLessEqual(brief["details_shown"], 8)
        self.assertNotIn("changes", brief)
        self.assertIn("changes", full)

    def test_review_projection_rebuild_equivalence(self):
        self.create_stage()
        self.submit("report", dict(reviews=[dict(token=self.show_review()["token"], result="reviewed-no-change")]))
        self.submit("end", dict(result="completed", note="reviewed"))
        before = self.show_review()
        self.hooks("db", "verify")
        # Rebuild a disposable test repository through the supported command.
        self.hooks("db", "rebuild")
        self.assertEqual(before, self.show_review())

    def test_end_consumes_review_without_duplicate_confirmation(self):
        self.create_stage()
        self.submit("end", dict(result="completed", note="created"))
        self.begin(track="stable", stage="chapter")
        token = self.show_review()["token"]
        self.submit("end", dict(result="completed", note="reviewed",
                                reviews=[dict(token=token, result="reviewed-no-change")]))
        self.assertEqual(self.events()[-1]["event_type"], "task.finished")

    def test_deferred_cannot_replace_stage_review_and_interval_is_opt_in(self):
        self.create_stage()
        self.submit("end", dict(result="completed", note="created"))
        self.begin(track="stable", stage="chapter")
        token = self.show_review()["token"]
        deferred_item = dict(result="deferred", reason="later")
        deferred_item["token"] = token
        finished = self.submit("end", dict(result="completed", note="later", reviews=[deferred_item]))
        self.assertEqual(json.loads(finished.stdout)["stage_review"]["result"], "reviewed-no-change")
        stage_reviews = [
            e for e in self.events()
            if e["event_type"] == "review.recorded" and e["payload"].get("object") == "stage:chapter"
        ]
        self.assertEqual(stage_reviews[-1]["payload"]["result"], "reviewed-no-change")
        self.assertFalse(self.show_review()["pending"])

        # Contradictory explicit --stage-review reviewed-no-change after stage edits is still rejected,
        # and deferred in reviews cannot replace updated when stage was edited.
        self.begin(track="stable", stage="chapter")
        self.hooks("stage", "update", "chapter", "--summary", "Edited summary")
        updated_token = self.show_review()["token"]
        conflict = self.submit("end", dict(result="completed", note="conflict", stage_review="reviewed-no-change"), check=False)
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("updated", conflict.stderr)
        deferred_updated = dict(result="deferred", reason="later")
        deferred_updated["token"] = updated_token
        auto_updated = self.submit("end", dict(result="completed", note="auto updated", reviews=[deferred_updated]))
        self.assertEqual(json.loads(auto_updated.stdout)["stage_review"]["result"], "updated")
        self.assertFalse(self.show_review()["pending"])

        # Opt-in positive review_interval_days enables periodic reminders, while 0 disables them.
        config_path = self.root / ".workflow-monitor/workflow.json"
        if not config_path.is_file():
            config_path = self.root / ".codex/project-maintenance-workflow.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["review_interval_days"] = 0
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(self.hooks("review", "list").returncode, 0)
        config["review_interval_days"] = -1
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.assertNotEqual(self.hooks("review", "list", check=False).returncode, 0)
        config["review_interval_days"] = 14
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(self.hooks("review", "list").returncode, 0)

    def test_stage_edit_and_review_share_one_batch(self):
        self.create_stage()
        self.submit("end", dict(result="completed", note="created"))
        self.begin(track="stable", stage="chapter")
        token = self.show_review()["token"]
        self.submit("report", dict(stage_update=dict(summary="new overview"), reviews=[dict(token=token, result="updated")]))
        review = next(e for e in reversed(self.events()) if e["event_type"] == "review.recorded")
        self.assertTrue(review["payload"]["evidence"])
        self.assertFalse(self.show_review()["pending"])

    def test_minimal_cli_flags_and_single_line_compact_receipts(self):
        self.hooks("install")
        self.configure_runner()
        self.git("add", ".")
        self.git("commit", "-m", "installed", check=False)

        started = self.hooks("start", "--scope", "minimal cli flow", "--compact")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(len(started.stdout.strip().splitlines()), 1)
        start_payload = json.loads(started.stdout)
        self.assertEqual(start_payload["result"], "success")
        self.assertNotIn("review_summary", start_payload)

        (self.root / "project_hooks/fast_check.py").write_text("ok=True\n", encoding="utf-8")
        reported = self.hooks("report", "--verify", "fast", "--compact")
        self.assertEqual(reported.returncode, 0, reported.stderr)
        self.assertEqual(len(reported.stdout.strip().splitlines()), 1)
        self.assertEqual(json.loads(reported.stdout)["result"], "success")

        ended = self.hooks("end", "--compact")
        self.assertEqual(ended.returncode, 0, ended.stderr)
        self.assertEqual(len(ended.stdout.strip().splitlines()), 1)
        self.assertEqual(json.loads(ended.stdout)["result"], "completed")

    def test_unchanged_stage_end_skips_redundant_review_recorded(self):
        self.create_stage()
        self.submit("end", dict(result="completed", note="created"))
        before_reviews = len([e for e in self.events() if e["event_type"] == "review.recorded"])
        self.begin(track="stable", stage="chapter")
        ended = self.hooks("end", "--compact")
        self.assertEqual(ended.returncode, 0, ended.stderr)
        self.assertEqual(len([e for e in self.events() if e["event_type"] == "review.recorded"]), before_reviews)
        finished = next(e for e in reversed(self.events()) if e["event_type"] == "task.finished")
        self.assertEqual(finished["payload"]["stage_review"]["result"], "reviewed-no-change")

    def test_review_list_compacts_fields_and_hides_closed_by_default(self):
        self.create_stage()
        listing = json.loads(self.hooks("review", "list", "--all").stdout)["items"]
        stage = next(item for item in listing if item["object"] == "stage:chapter")
        self.assertNotIn("deferred", stage)
        self.assertNotIn("last_reviewed_at", stage)
        self.assertEqual(stage["title"], "Chapter")

        self.hooks("stage", "update", "chapter", "--summary", "Done", "--evidence", "Proof", "--status", "completed")
        default_items = json.loads(self.hooks("review", "list", "--all").stdout)["items"]
        self.assertFalse(any(item["object"] == "stage:chapter" for item in default_items))
        with_closed = json.loads(self.hooks("review", "list", "--all", "--include-closed").stdout)["items"]
        closed_stage = next(item for item in with_closed if item["object"] == "stage:chapter")
        self.assertNotIn("reasons", closed_stage)
