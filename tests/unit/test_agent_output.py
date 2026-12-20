from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from project_hooks.infrastructure.persistence.read_model import (
    MaintenanceReadModel,
    ReadModelError,
    git_state_inline,
    git_state_summary,
)
from project_hooks.ui.cli.agent_output import brief_context, compact_result, markdown_view, verification_view
from project_hooks.ui.cli.commands import markdown_context


def context_fixture(active=True):
    scope = "Improve CLI summaries while preserving task verification and existing interfaces."
    state = dict(goal=scope, current_step="Implement summaries", judgment="Keep full output compatible",
                 breakpoint="Projection ready", blocker="none", next_steps=["Run tests"], status="working")
    receipt = dict(suite="fast", result="passed", tests=103, failures=0, fingerprint="a" * 64,
                   runner_hash="b" * 64, head="c" * 40, task_id="task-1")
    verification = dict(status="passed", profile="auto", fingerprint="a" * 64,
                        required_suites=["fast"], receipts=[receipt], accepted=[receipt], problems=[])
    stage = dict(stage_id="stage-1", title="CLI maintenance", goal="Reduce repeated context",
                 status="active", summary="Backward-compatible agent-facing output",
                 current_step="Review interfaces", next_step="Test compatibility", blocker="none", revisions=[])
    history = [dict(task_id=f"previous-{i}", occurred_at="2026-09-01", task="Previous maintenance",
                    result="Completed and validated", main_goal_change="unchanged") for i in range(3)]
    attempts = [dict(attempt_id=f"attempt-{i}", branch=f"experiment/topic-{i}", state="validated",
                     hypothesis="Compare CLI context designs", evidence=["Unit and integration validation"],
                     conclusion="Preserve protocol compatibility", progress="Completed", current_step="Done",
                     next_step="Observe use") for i in range(8)]
    return dict(branch="main", contract=dict(application_version="2.0.0", schema_version=5, core_read_order=["maintenance/CORE.md"]),
                state=state, overview_state=deepcopy(state), field_sources={},
                project_profile=dict(description="Workflow lifecycle tool", big_goal="Auditable research work"),
                active_task=dict(task_id="task-1", scope=scope, acceptance=["Full output unchanged", "Safety gates retained"],
                                 track="stable", lifecycle_phase="active", changed_paths=["cli.py"]) if active else None,
                checkpoint_status="fresh" if active else "not-applicable", verification=verification if active else None,
                finish_preflight=dict(status="ready", blockers=[], warnings=[], facts=dict(verification=verification)) if active else None,
                required_actions=[], git_state=dict(relation="synced", branch="main", upstream_ref="origin/main",
                                                     local_head="c" * 40, upstream_head="c" * 40),
                current_stage=stage, latest_stage=deepcopy(stage), stages=[deepcopy(stage)],
                attempts=attempts, active_attempts=[], recent_handoffs=history, research_attention=[])


class AgentOutputTests(unittest.TestCase):
    def test_brief_preserves_task_and_does_not_mutate_source(self):
        source = context_fixture()
        original = deepcopy(source)
        result = brief_context(source)
        self.assertEqual(result["task"]["scope"], source["active_task"]["scope"])
        self.assertEqual(result["task"]["acceptance"], source["active_task"]["acceptance"])
        self.assertEqual(result["gate"]["required_suites"], source["verification"]["required_suites"])
        self.assertEqual(source, original)

    def test_idle_does_not_present_old_checkpoint_as_active(self):
        result = brief_context(context_fixture(False))
        self.assertIsNone(result["task"])
        self.assertEqual(result["last_completed"]["task_id"], "previous-0")
        self.assertNotIn("Implement summaries", markdown_view(result, view="brief"))

    def test_blockers_warnings_and_long_acceptance_are_not_truncated(self):
        source = context_fixture()
        source["active_task"]["track"] = "experiment"
        source["active_task"]["acceptance"] = ["详细验收" * 400]
        blockers = [dict(code=f"BLOCK-{i}", message=f"Failure {i}", next_action=f"repair-{i}") for i in range(12)]
        source["finish_preflight"].update(status="blocked", blockers=blockers, warnings=[dict(code="WARN", message="Review evidence")])
        source["verification"].update(status="blocked", problems=[dict(suite="fast", reason="stale", command="python scripts/run_tests.py fast")])
        source["required_actions"] = [item["next_action"] for item in blockers]
        brief = brief_context(source)
        gate = verification_view(source)
        self.assertEqual(gate["blockers"], blockers)
        self.assertEqual(gate["next_actions"], source["required_actions"])
        self.assertEqual(gate["problems"], source["verification"]["problems"])
        rendered = markdown_view(brief, view="brief")
        for required in ["详细验收" * 400, "Review evidence", "repair-11"]:
            self.assertIn(required, rendered)

    def test_prior_task_progress_not_attributed_to_new_task(self):
        source = context_fixture()
        source["field_sources"] = {"current_step": {"task_id": "previous-0"}}
        self.assertNotIn("current_step", brief_context(source)["task"])

    def test_compact_receipt_preserves_warning_and_result(self):
        source = dict(task_id="task", result="completed", changed_paths=["a", "b"],
                      verification=context_fixture()["verification"]["receipts"],
                      warnings=["must review"], next_actions=["inspect"], evidence="long audit evidence")
        result = compact_result(source)
        self.assertEqual(result["changed_count"], 2)
        self.assertEqual(result["warnings"], source["warnings"])
        self.assertEqual(result["verification"][0]["tests"], 103)
        self.assertNotIn("evidence", result)

    def test_representative_context_size_budget(self):
        for active in (False, True):
            with self.subTest(active=active):
                source = context_fixture(active)
                brief = brief_context(source)
                self.assertLessEqual(len(markdown_view(brief, view="brief")), len(markdown_context(source)) * .45)
                self.assertLessEqual(len(json.dumps(brief, ensure_ascii=False)), len(json.dumps(source, ensure_ascii=False)) * .2)

    def test_phase4_brief_and_compact_trimming(self):
        idle = context_fixture(False)
        idle["git_state"].update(ahead=0, behind=0)
        brief = brief_context(idle)
        self.assertNotIn("schema_version", brief["contract"])
        self.assertNotIn("ahead", brief["git"])
        self.assertNotIn("behind", brief["git"])
        self.assertNotIn("gate", brief)

        compact = compact_result({"task_id": "t-1", "result": "success", "warnings": [], "blocker": None, "next": ["run"]})
        self.assertEqual(compact, {"task_id": "t-1", "result": "success", "next": ["run"]})

    def test_phase7_brief_and_full_markdown_slimming(self):
        source = context_fixture(True)
        source["state"]["blocker"] = "无"
        source["overview_state"]["blocker"] = "无"
        source["git_state"].update(relation="ahead", ahead=2, behind=0)
        brief = brief_context(source)
        self.assertNotIn("blocker", brief["task"])
        self.assertNotIn("stage", brief)
        self.assertEqual(brief["git"]["ahead"], 2)
        self.assertNotIn("behind", brief["git"])
        rendered = markdown_view(brief, view="brief")
        self.assertNotIn("规范入口=", rendered)

        idle = context_fixture(False)
        idle["recent_handoffs"][0]["occurred_at"] = "2026-11-26 21:00:00（Asia/Shanghai）"
        idle_brief = brief_context(idle)
        self.assertEqual(idle_brief["last_completed"]["occurred_at"], "2026-11-26 21:00:00")
        self.assertNotIn("Asia/Shanghai", markdown_view(idle_brief, view="brief"))

        full_md = markdown_context(source)
        self.assertNotIn("## 当前工作目标", full_md)
        self.assertNotIn("## 研究注意事项", full_md)
        self.assertIn("## 带来源的投影状态", full_md)

    def test_local_only_repo_reports_local_relation_without_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            model = MaintenanceReadModel(
                repo / ".project_hooks" / "maintenance.sqlite3",
                repo / "maintenance" / "events.jsonl",
                lambda: "main",
                repo=repo,
            )
            state = model.git_state()
            self.assertEqual(state["relation"], "local")
            self.assertIsNone(state["upstream_ref"])
            self.assertIsNone(state["error"])
            self.assertNotIn("Needed a single revision", json.dumps(state, ensure_ascii=False))
            self.assertIn("关系：本地", git_state_summary(state))
            self.assertIn("本地", git_state_inline(state))
            self.assertNotIn("origin/main", git_state_summary(state))

            source = context_fixture(False)
            source["git_state"] = state
            brief = brief_context(source)
            self.assertEqual(brief["git"], {"relation": "local"})
            rendered = markdown_view(brief, view="brief")
            self.assertIn("Git：relation=local", rendered)
            self.assertNotIn("Needed a single revision", rendered)

            # Real git errors must still report unavailable with error detail.
            with patch.object(model, "_git", side_effect=[state["head"], ReadModelError("fatal: corrupt object")]):
                failed = model.git_state()
            self.assertEqual(failed["relation"], "unavailable")
            self.assertIn("corrupt object", failed["error"])

    def test_brief_deduplicates_pending_resources(self):
        source = context_fixture(True)
        source["finish_preflight"]["warnings"] = [
            {"code": "RESOURCE_PENDING", "message": "notes.md 未登记", "next_action": "catalog reconcile"},
        ]
        source["finish_preflight"]["pending_resources"] = [
            {"code": "RESOURCE_UNREGISTERED", "message": "notes.md 未登记"},
        ]
        brief = brief_context(source)
        self.assertNotIn("pending_resources", brief["gate"])
        self.assertNotIn("reviews", brief)
        self.assertNotIn("research_attention", brief)

        rendered = markdown_view(brief, view="brief")
        self.assertEqual(rendered.count("notes.md 未登记"), 1)
        self.assertNotIn("pending_resources", rendered)
        self.assertLess(len(markdown_view(brief_context(context_fixture(True)), view="brief")), 600)
        self.assertLess(len(markdown_view(brief_context(context_fixture(False)), view="brief")), 600)

        # Unlisted pending_resources must not be silently dropped.
        source["finish_preflight"]["pending_resources"].append(
            {"code": "RESOURCE_UNREGISTERED", "message": "extra.md 未登记"},
        )
        gate = verification_view(source)
        self.assertEqual(gate["pending_resources"], [{"code": "RESOURCE_UNREGISTERED", "message": "extra.md 未登记"}])

        compact = compact_result({"task_id": "t-1", "result": "success", "review_summary": {"pending_count": 4}})
        self.assertNotIn("review_summary", compact)
