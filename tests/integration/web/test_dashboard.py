from __future__ import annotations

import base64
import copy
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks import __version__
from project_hooks.cli import build_parser
from project_hooks.infrastructure.system.dashboard_views import DashboardViews
from project_hooks.ui.web.bridge import (
    WEBVIEW2_DOWNLOAD_URL,
    WebDashboardBridge,
    asset_root,
)
from project_hooks.ui.web.glossary import STATUS_GLOSSARY
from project_hooks.ui.web.projections import (
    research_stages,
    web_snapshot,
)


def sample_snapshot() -> dict:
    return {
        "branch": "experiment/web-dashboard-v2",
        "health": {"status": "passed", "events": 3},
        "context": {
            "active_task": {"task_id": "task-1", "goal": "Build web UI"},
            "stages": [
                {"stage_id": "stage-1", "sequence": 1, "title": "Foundation", "status": "completed",
                 "goal": "Build the foundation", "summary": "Foundation completed",
                 "current_step": "Legacy fallback", "started_at": "2026-01-01 00:00:00",
                 "finished_at": "2026-01-31 23:59:59"},
                {"stage_id": "stage-2", "sequence": 2, "title": "Web", "status": "active",
                 "goal": "Build the workbench", "summary": "", "current_step": "Implement cards",
                 "started_at": "2026-02-01 00:00:00", "finished_at": None},
            ],
            "current_stage": {"stage_id": "stage-2", "sequence": 2, "title": "Web", "status": "active"},
        },
        "history": [], "events": [
            {"event_id":"v5","occurred_at":"2026-01-01 00:00:00","event_type":"project_state.updated","task_id":"task-0","payload":{"main_goal_version":"v5","goal":"Foundation","judgment":"Foundation accepted"}},
            {"event_id":"v6","occurred_at":"2026-02-01 00:00:00","event_type":"project_state.updated","task_id":"task-1","payload":{"main_goal_version":"v6","goal":"Web","judgment":"Web started","status":"active"}},
            {"event_id":"v6-final","occurred_at":"2026-02-01 12:00:00","event_type":"project_state.updated","task_id":"task-1","payload":{"main_goal_version":"v6","goal":"Maintenance task","judgment":"Web delivered","status":"completed"}},
            {"event_id":"done","occurred_at":"2026-02-02 00:00:00","event_type":"task.finished","task_id":"task-1","payload":{}},
        ], "search_index": [],
        "resource_directories": [{"name":"theory","kind":"theory","path":"resources/theory","label":"理论","description":"理论、假设、定义和推导","actual_files":1,"indexed_files":1,"status":"ok"}], "diagnostics": {},
        "task_details": {
            "task-1": {"goal": "Build web UI", "branch": "experiment/web-dashboard-v2",
                       "started_at": "2026-02-02 00:00:00", "finished_at": "2026-02-02 12:00:00"},
        },
        "attempt": {
            "attempt_id": "attempt-1", "goal": "Try WebView2", "state": "active",
            "branch": "experiment/web-dashboard-v2", "stage_id": "stage-2",
            "hypothesis": "A local bridge is sufficient", "evidence": ["contract test"],
        },
        "attempts": [{
            "attempt_id": "attempt-1", "goal": "Try WebView2", "state": "active", "track": "experiment",
            "branch": "experiment/web-dashboard-v2", "stage_id": "stage-2", "created_at": "2026-02-03 00:00:00",
            "conclusion": "", "progress": "Bridge contract works",
        }],
        "explorations": [{
            "event_id": "explore-1", "goal": "Prior experiment", "result": "negative",
            "branch": "experiment/web-dashboard-v2", "task_id": "task-1", "occurred_at":"2026-02-03 00:00:00", "evidence": "too large",
        }],
        "catalog_items": [
            {"item_id": "t1", "kind": "theory", "kind_label": "理论", "title": "Theory",
             "status": "active", "branch": "main", "task_id": "task-1", "path":"resources/theory/theory.md", "created_at":"2026-01-15 00:00:00", "tags": [], "metadata": {}},
            {"item_id": "p1", "kind": "literature", "kind_label": "文献", "title": "Paper",
             "status": "active", "branch": "main", "task_id": "", "created_at":"2026-01-15 00:00:00", "path":"resources/source/paper.pdf", "tags": [], "metadata": {}},
            {"item_id": "s1", "kind": "simulation", "kind_label": "仿真", "title": "Simulation",
             "status": "active", "branch": "main", "task_id": "missing-task", "created_at":"2025-12-01 00:00:00", "path":"resources/analysis/sim.py", "tags": [], "metadata": {}},
        ],
        "catalog_relations": [{
            "relation_id": "r1", "source_id": "p1", "target_id": "t1",
            "relation_type": "supports", "note": "registered evidence",
        }],
    }


class FakeProvider:
    def __init__(self, root: Path, *, fail_after: int | None = None, delay: float = 0):
        self.project_root = root
        self.fail_after = fail_after
        self.delay = delay
        self.loads = 0

    def load(self) -> dict:
        self.loads += 1
        if self.delay:
            time.sleep(self.delay)
        if self.fail_after is not None and self.loads > self.fail_after:
            raise RuntimeError("injected refresh failure")
        return sample_snapshot()

    def check_for_updates(self) -> dict:
        return {"status": "current"}

    def refresh_software_delivery(self, release: dict) -> dict:
        return {"status": "refreshed", "release": release}


class WebProjectionTests(unittest.TestCase):
    def test_research_stages_sort_current_and_summary_fallback(self) -> None:
        projection = research_stages(sample_snapshot())
        self.assertEqual([row["sequence"] for row in projection["items"]], [2, 1])
        self.assertEqual(projection["current"]["stage_id"], "stage-2")
        self.assertEqual(projection["items"][0]["work_summary"], "Implement cards")
        self.assertEqual(projection["items"][1]["work_summary"], "Foundation completed")

    def test_dashboard_assets_include_read_only_research_attention_card(self) -> None:
        script = (Path(__file__).parents[3] / "project_hooks" / "ui" / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        styles = (Path(__file__).parents[3] / "project_hooks" / "ui" / "web" / "assets" / "dashboard-components.css").read_text(encoding="utf-8")
        self.assertIn('function attentionStatus(c)', script)
        self.assertIn('class="attention-status ${count ? "needs-attention" : "clear"}"', script)
        self.assertIn('l("需关注", "Needs attention")', script)
        self.assertIn('l("无需关注", "Clear")', script)
        self.assertIn('这不表示研究已完成，也不排除未知风险', script)
        self.assertIn('.attention-status.needs-attention>summary b', styles)
        self.assertIn('function attentionCard(c)', script)
        self.assertIn('data-attention-target', script)
        self.assertIn('研究注意事项', script)
        self.assertIn('Research attention', script)
        self.assertIn('MAX 3 · READ ONLY', script)
        self.assertIn('function overviewSignalsCard(s)', script)
        self.assertIn('signalOpen: new Set()', script)
        self.assertIn('data-signal-key="hard_issues"', script)
        self.assertIn('data-signal-key="pending_decisions"', script)
        self.assertIn('details[data-signal-key]', script)
        self.assertIn('details.signal-strip > summary', styles)
        self.assertIn('.signal-toggle-hint', styles)
        self.assertIn('硬异常：无问题（文件完整性 · 目录登记 · 工作区冲突 · 任务状态）', script)
        self.assertIn('待拍板：无待决策项（待合入探索 · 显式判断修订）', script)

    def test_dashboard_assets_show_optional_physics_roadmap_entry(self) -> None:
        script = (Path(__file__).parents[3] / "project_hooks" / "ui" / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('function guidesSettings()', script)
        self.assertIn('state.runtime.physics_roadmap_available', script)
        self.assertIn('state.runtime.research_understanding_guide_available', script)
        self.assertIn('id="open-physics-research-roadmap"', script)
        self.assertIn('id="open-understanding-guide"', script)
        self.assertIn('invoke("open_physics_research_roadmap")', script)
        self.assertIn('invoke("open_research_understanding_guide")', script)
        self.assertIn("不构成必经阶段或完成门禁", script)

    def test_research_stages_preserve_revision_and_pause_projection(self) -> None:
        source = sample_snapshot()
        source["context"]["stages"][0]["revisions"] = [{
            "revision": "Evidence overturned the old model", "summary": "New model",
            "evidence": ["experiment-2"], "occurred_at": "2026-02-02 00:00:00",
        }]
        source["context"]["stages"][0]["pause"] = {
            "kind": "temporary-closure", "note": "Sufficient for now",
            "occurred_at": "2026-02-03 00:00:00",
        }
        source["context"]["stages"][0]["status"] = "paused"
        projected = research_stages(source)["items"]
        chapter = next(item for item in projected if item["stage_id"] == "stage-1")
        self.assertEqual(chapter["revisions"][0]["summary"], "New model")
        self.assertEqual(chapter["pause"]["kind"], "temporary-closure")

    def test_research_stages_assign_materials_by_task_then_created_time(self) -> None:
        projection = research_stages(sample_snapshot())
        by_id = {row["stage_id"]: row for row in projection["items"]}
        self.assertEqual([item["item_id"] for item in by_id["stage-2"]["materials"]], ["t1"])
        self.assertEqual([item["item_id"] for item in by_id["stage-1"]["materials"]], ["p1", "s1"])
        self.assertEqual(projection["unassigned_materials"], [])

    def test_research_stages_assign_attempts_explicitly_then_by_time(self) -> None:
        source = sample_snapshot()
        source["attempts"] += [
            {"attempt_id":"historic", "goal":"Historic", "state":"negative", "track":None,
             "branch":"research/historic", "stage_id":None, "created_at":"2026-01-10 00:00:00",
             "conclusion":"No effect", "progress":""},
            {"attempt_id":"orphan", "goal":"Orphan", "state":"paused", "track":"sandbox",
             "branch":"sandbox/orphan", "stage_id":None, "created_at":None,
             "conclusion":"", "progress":"Waiting"},
        ]
        projection = research_stages(source)
        by_id = {row["stage_id"]: row for row in projection["items"]}
        self.assertEqual(by_id["stage-2"]["explorations"][0]["conclusion"], "Bridge contract works")
        self.assertEqual(by_id["stage-1"]["explorations"][0]["attempt_id"], "historic")
        self.assertEqual(by_id["stage-1"]["explorations"][0]["track"], "research")
        self.assertEqual(projection["unassigned_explorations"][0]["attempt_id"], "orphan")

    def test_research_stages_assign_gap_to_following_stage(self) -> None:
        source = sample_snapshot()
        source["context"]["stages"][1].update({
            "status": "completed", "finished_at": "2026-02-10 00:00:00",
        })
        source["context"]["stages"].append({
            "stage_id": "stage-3", "sequence": 3, "title": "Maintain", "status": "active",
            "goal": "Maintain", "summary": "", "current_step": "Refine",
            "started_at": "2026-03-01 00:00:00", "finished_at": None,
        })
        source["attempts"] = [{
            "attempt_id": "gap", "goal": "Gap work", "state": "validated", "track": None,
            "branch": "experiment/gap", "stage_id": None, "created_at": "2026-02-20 00:00:00",
            "conclusion": "done", "progress": "",
        }]
        projection = research_stages(source)
        stage3 = next(stage for stage in projection["items"] if stage["stage_id"] == "stage-3")
        self.assertEqual(stage3["explorations"][0]["attempt_id"], "gap")

    def test_research_stages_choose_highest_sequence_for_overlapping_intervals(self) -> None:
        source = sample_snapshot()
        source["context"]["stages"][0]["finished_at"] = None
        source["catalog_items"][1]["created_at"] = "2026-02-03 00:00:00"
        projection = research_stages(source)
        by_id = {row["stage_id"]: row for row in projection["items"]}
        self.assertEqual([item["item_id"] for item in by_id["stage-2"]["materials"]], ["t1", "p1"])
        self.assertEqual([item["item_id"] for item in by_id["stage-1"]["materials"]], ["s1"])

    def test_research_stages_without_active_stage_has_no_current(self) -> None:
        source = sample_snapshot()
        for stage in source["context"]["stages"]:
            stage["status"] = "completed"
        projection = research_stages(source)
        self.assertIsNone(projection["current"])
        self.assertFalse(any(stage["is_current"] for stage in projection["items"]))

    def test_research_stages_assign_after_last_and_keep_no_stage_records_unassigned(self) -> None:
        source = sample_snapshot()
        source["context"]["stages"][1].update({
            "status": "completed", "finished_at": "2026-02-10 00:00:00",
        })
        source["attempts"] = [{
            "attempt_id": "late", "goal": "Late work", "state": "validated", "track": None,
            "branch": "experiment/late", "stage_id": None, "created_at": "2026-04-01 00:00:00",
            "conclusion": "done", "progress": "",
        }]
        projection = research_stages(source)
        stage2 = next(stage for stage in projection["items"] if stage["stage_id"] == "stage-2")
        self.assertEqual(stage2["explorations"][0]["attempt_id"], "late")

        source["context"]["stages"] = []
        without_stages = research_stages(source)
        self.assertEqual(without_stages["unassigned_explorations"][0]["attempt_id"], "late")
        self.assertEqual(len(without_stages["unassigned_materials"]), 3)

    def test_web_snapshot_does_not_mutate_source(self) -> None:
        source = sample_snapshot()
        original = copy.deepcopy(source)
        projected = web_snapshot(source)
        self.assertEqual(source, original)
        self.assertNotIn("research", source)
        self.assertIn("research", projected)
        self.assertIn("stages", projected["research"])
        self.assertIn("status_glossary", projected)
        self.assertIn("search_index", projected)
        self.assertNotIn("evidence_matrix", projected["research"])
        self.assertNotIn("graph", projected["research"])
        self.assertNotIn("explorations", projected["research"])

    def test_web_snapshot_scopes_projections_by_view(self) -> None:
        source = sample_snapshot()
        ov = web_snapshot(source, view="overview")
        self.assertIn("research", ov)
        self.assertIn("status_glossary", ov)
        self.assertEqual(ov["search_index"], [])
        ws = web_snapshot({"branch": "main"}, view="workspaces")
        self.assertNotIn("research", ws)
        self.assertNotIn("status_glossary", ws)
        self.assertNotIn("search_index", ws)
        st = web_snapshot({"branch": "main", "events": [], "events_count": 4}, view="settings")
        self.assertNotIn("research", st)
        self.assertNotIn("status_glossary", st)
        self.assertNotIn("search_index", st)
        sr = web_snapshot({"search_index": [{"id": "1"}]}, view="search")
        self.assertNotIn("research", sr)
        self.assertNotIn("status_glossary", sr)
        self.assertEqual(sr["search_index"], [{"id": "1"}])

class WebDashboardBridgeTests(unittest.TestCase):
    def test_slow_search_does_not_block_another_page(self):
        entered, release, workflow_done = threading.Event(), threading.Event(), threading.Event()
        provider = FakeProvider(self.root)
        def load(view, *, force=False):
            if view == "search":
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test did not release search")
            return {"branch": view}
        provider.load_view = load
        bridge = WebDashboardBridge(provider)
        responses = {}
        def workspaces():
            responses["workspaces"] = bridge.refresh_view("workspaces")
            workflow_done.set()
        search = threading.Thread(target=lambda: responses.update(search=bridge.refresh_view("search")))
        fast = threading.Thread(target=workspaces)
        search.start()
        try:
            self.assertTrue(entered.wait(2))
            fast.start()
            self.assertTrue(workflow_done.wait(2), "workspaces waited for the unrelated search request")
            self.assertNotIn("search", responses)
        finally:
            release.set()
            search.join(5)
            if fast.ident is not None:
                fast.join(5)
        self.assertTrue(responses["workspaces"]["ok"])
        self.assertTrue(responses["search"]["ok"])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "resources" / "theory").mkdir(parents=True)
        (self.root / "resources" / "theory" / "theory.md").write_text("x", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_refresh_contract_and_unchanged_token(self) -> None:
        bridge = WebDashboardBridge(FakeProvider(self.root), refresh_seconds=2.5)
        ready = bridge.ready()["data"]
        self.assertEqual(ready["refresh_seconds"], 2.5)
        self.assertEqual(ready["version"], __version__)
        self.assertIn("source_commit", ready["build_identity"])
        first = bridge.bootstrap()
        self.assertTrue(first["ok"])
        token = first["data"]["state_token"]
        second = bridge.refresh(token, False)
        self.assertTrue(second["ok"])
        self.assertTrue(second["data"]["unchanged"])
        self.assertEqual(second["data"]["changed_sections"], [])
        self.assertIsNone(second["data"]["snapshot"])

    def test_failed_refresh_keeps_last_good_snapshot(self) -> None:
        bridge = WebDashboardBridge(FakeProvider(self.root, fail_after=1))
        first = bridge.bootstrap()
        failed = bridge.refresh(first["data"]["state_token"], True)
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["data"]["stale"])
        self.assertEqual(failed["data"]["snapshot"]["branch"], "experiment/web-dashboard-v2")

    def test_page_refresh_is_lazy_and_keeps_its_own_last_good_snapshot(self) -> None:
        provider = FakeProvider(self.root)
        bridge = WebDashboardBridge(lambda: provider, project_root=self.root)
        with patch.object(provider, "load_view", create=True) as load:
            bridge.ready()
            load.assert_not_called()
            load.return_value = {"branch": "main", "context": {"project_profile": {"big_goal": "Verify"}}}
            first = bridge.refresh_view("overview")
            self.assertTrue(first["ok"])
            load.assert_called_once_with("overview", force=False)
            load.side_effect = OSError("temporarily unavailable")
            previous = bridge.refresh_view("overview", first["data"]["state_token"])
            self.assertTrue(previous["data"]["stale"])
            self.assertEqual(previous["data"]["updated_at"], first["data"]["updated_at"])
            self.assertEqual(previous["data"]["snapshot"]["context"]["project_profile"]["big_goal"], "Verify")
            failure = bridge.refresh_view("search")
            self.assertIsNone(failure["data"]["snapshot"])
            self.assertEqual(bridge.refresh_view("invalid")["error"]["code"], "invalid_parameters")

    def test_refresh_calls_are_coalesced(self) -> None:
        provider = FakeProvider(self.root, delay=.05)
        bridge = WebDashboardBridge(provider)
        results: list[dict] = []
        threads = [threading.Thread(target=lambda: results.append(bridge.refresh())) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(provider.loads, 1)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(result["ok"] for result in results))

    def test_resource_open_contract_rejects_unlisted_and_reveals_registered_file(self) -> None:
        bridge = WebDashboardBridge(FakeProvider(self.root))
        self.assertEqual(bridge.open_resource_directory("../secret")["error"]["code"], "invalid_path")
        with patch("project_hooks.infrastructure.system.external_navigation.subprocess.Popen") as runner:
            self.assertTrue(bridge.open_resource_directory("resources/theory")["ok"])
            self.assertTrue(bridge.reveal_resource_file("t1")["ok"])
            self.assertEqual(runner.call_count, 2)
        self.assertEqual(bridge.reveal_resource_file("fake")["error"]["code"], "not_found")

    def test_physics_roadmap_open_uses_only_fixed_maintenance_path(self) -> None:
        roadmap = self.root / "maintenance/PHYSICS_RESEARCH_ROADMAP.md"
        roadmap.parent.mkdir(parents=True)
        roadmap.write_text("# Research roadmap\n", encoding="utf-8")
        bridge = WebDashboardBridge(FakeProvider(self.root))

        self.assertTrue(bridge.ready()["data"]["physics_roadmap_available"])
        with patch("project_hooks.infrastructure.system.external_navigation.open_file_default") as opener:
            result = bridge.open_physics_research_roadmap()
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["path"], "maintenance/PHYSICS_RESEARCH_ROADMAP.md")
        opener.assert_called_once_with(roadmap.resolve())

        with patch("project_hooks.infrastructure.system.external_navigation.open_file_default", side_effect=OSError("no default app")):
            failed = bridge.open_physics_research_roadmap()
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["error"]["code"], "open_failed")

    def test_physics_roadmap_is_hidden_and_open_rejected_when_missing(self) -> None:
        bridge = WebDashboardBridge(FakeProvider(self.root))
        self.assertFalse(bridge.ready()["data"]["physics_roadmap_available"])
        result = bridge.open_physics_research_roadmap()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "missing_path")

    def test_registered_nested_folder_open_is_allowed_but_unregistered_is_rejected(self):
        folder = self.root / "resources/theory/nested"
        folder.mkdir()
        source = sample_snapshot()
        source["catalog_folders"] = [{"folder_id": "nested", "path": "resources/theory/nested", "status": "active"}]
        provider = FakeProvider(self.root)
        with patch.object(provider, "load", return_value=source), patch("project_hooks.infrastructure.system.external_navigation.open_directory") as opener:
            bridge = WebDashboardBridge(provider)
            bridge.bootstrap()
            self.assertTrue(bridge.open_resource_directory("resources/theory/nested")["ok"])
            self.assertEqual(bridge.open_resource_directory("resources/theory/unknown")["error"]["code"], "invalid_path")
            opener.assert_called_once()

    def test_resource_reveal_opens_simulation_bundle_directory(self) -> None:
        bundle = self.root / "resources" / "analysis" / "simulation-project"
        bundle.mkdir(parents=True)
        source = sample_snapshot()
        source["catalog_items"].append({
            "item_id": "bundle-1", "kind": "simulation", "kind_label": "模拟资料包",
            "title": "Simulation project", "status": "active",
            "path": "resources/analysis/simulation-project", "metadata": {"entry_type": "bundle"},
        })
        provider = FakeProvider(self.root)
        with patch.object(provider, "load", return_value=source), patch(
            "project_hooks.infrastructure.system.external_navigation.open_directory"
        ) as opener:
            bridge = WebDashboardBridge(provider)
            bridge.bootstrap()
            result = bridge.reveal_resource_file("bundle-1")
        self.assertTrue(result["ok"])
        opener.assert_called_once()
        self.assertTrue(opener.call_args.args[0].samefile(bundle))

    def test_open_resource_file_enforces_allowlist_and_dispatches_openers(self) -> None:
        target_file = (self.root / "resources" / "theory" / "theory.md").resolve()
        bundle = (self.root / "resources" / "analysis" / "simulation-project").resolve()
        bundle.mkdir(parents=True)
        (self.root / "secret.txt").write_text("secret", encoding="utf-8")
        (self.root / "maintenance").mkdir(exist_ok=True)
        (self.root / "maintenance" / "note.md").write_text("note", encoding="utf-8")

        source = sample_snapshot()
        source["catalog_items"].extend([
            {"item_id": "bundle-1", "kind": "simulation", "title": "Bundle", "status": "active",
             "path": "resources/analysis/simulation-project", "metadata": {"entry_type": "bundle"}},
            {"item_id": "escape-1", "kind": "other", "title": "Escape", "status": "active",
             "path": "resources/../secret.txt", "metadata": {}},
            {"item_id": "outside-1", "kind": "other", "title": "Outside", "status": "active",
             "path": "maintenance/note.md", "metadata": {}},
            {"item_id": "root-1", "kind": "other", "title": "Root", "status": "active",
             "path": "resources", "metadata": {}},
            {"item_id": "missing-1", "kind": "theory", "title": "Missing", "status": "active",
             "path": "resources/theory/does-not-exist.md", "metadata": {}},
        ])
        provider = FakeProvider(self.root)
        with patch.object(provider, "load", return_value=source):
            bridge = WebDashboardBridge(provider)
            bridge.bootstrap()

            self.assertEqual(bridge.open_resource_file("")["error"]["code"], "invalid_parameters")
            self.assertEqual(bridge.open_resource_file(None)["error"]["code"], "invalid_parameters")
            self.assertEqual(bridge.open_resource_file("unregistered")["error"]["code"], "not_found")
            self.assertEqual(bridge.open_resource_file("escape-1")["error"]["code"], "invalid_path")
            self.assertEqual(bridge.open_resource_file("outside-1")["error"]["code"], "invalid_path")
            self.assertEqual(bridge.open_resource_file("root-1")["error"]["code"], "invalid_path")
            self.assertEqual(bridge.open_resource_file("missing-1")["error"]["code"], "missing_path")

            with patch("project_hooks.infrastructure.system.external_navigation.open_file_default") as file_opener:
                res = bridge.open_resource_file("t1")
                self.assertTrue(res["ok"])
                self.assertEqual(res["data"], {"item_id": "t1", "path": "resources/theory/theory.md"})
                file_opener.assert_called_once()
                self.assertTrue(file_opener.call_args.args[0].samefile(target_file))

            with patch("project_hooks.infrastructure.system.external_navigation.open_directory") as dir_opener:
                res_dir = bridge.open_resource_file("bundle-1")
                self.assertTrue(res_dir["ok"])
                self.assertEqual(res_dir["data"], {"item_id": "bundle-1", "path": "resources/analysis/simulation-project"})
                dir_opener.assert_called_once()
                self.assertTrue(dir_opener.call_args.args[0].samefile(bundle))

            with patch("project_hooks.infrastructure.system.external_navigation.open_file_default", side_effect=OSError("no app")):
                failed = bridge.open_resource_file("t1")
                self.assertFalse(failed["ok"])
                self.assertEqual(failed["error"]["code"], "open_failed")

    def test_dashboard_views_overview_signals_and_workspaces_action_matrix(self) -> None:
        class StubModel:
            def __init__(self, root: Path):
                self.journal_path = root / "maintenance" / "events.jsonl"

            def branch_provider(self) -> str:
                return "main"

            def dashboard_overview(self, branch: str) -> dict:
                overview = sample_snapshot()
                overview["branch"] = branch
                overview["context"]["reviews"] = [{
                    "object": "resource:p1",
                    "title": "Paper",
                    "reason_codes": ["integrity_issue"],
                    "issues": ["missing_file"],
                }]
                overview["context"]["stages"][1]["revisions"] = [{
                    "revision": "Model adjusted",
                    "summary": "Updated assumptions",
                    "occurred_at": "2026-02-05 00:00:00",
                }]
                overview["attempts"] = [
                    {"attempt_id": "att-val", "goal": "Validated approach", "state": "validated",
                     "branch": "experiment/validated-1"},
                    {"attempt_id": "att-arch", "goal": "Archived validated", "state": "validated",
                     "branch": "archive/validated-2", "archive_branch": "archive/validated-2"},
                ]
                return overview

            def dashboard_snapshot(self, *, view: str) -> dict:
                return {"branch": "main", "view": view}

        class StubSearch:
            def load(self, *, force: bool = False) -> dict:
                return {"search_index": []}

        class StubActionService:
            def snapshot(self, *, force: bool = False):
                return {"branch": "main", "lifecycle_step": {"index": 2, "label": "工作中"}, "state_token": "tok-1"}

        views = DashboardViews(self.root, StubModel(self.root), StubSearch(), lambda: {})
        monitor_payload = {
            "enabled": True,
            "conflicts": [{"conflict_id": "c1", "object": "path:notes.md", "status": "pending",
                           "sources": [{"branch": "experiment/a"}]}],
            "migration_conflicts": [{"path": "resources/old.md", "reason": "hash_mismatch"}],
            "sync_failures": [{"path": "worktree-x", "error": "git error"}],
            "workflows": [{"workflow_id": "wf-1", "topic": "blocked-exp", "branch": "experiment/blocked",
                           "status": "open", "current_status": "blocked", "issues": ["missing worktree"]}],
        }
        with patch.object(views, "workspaces", return_value=monitor_payload):
            overview = views.load("overview", force=True)
        signals = overview["overview_signals"]
        self.assertEqual([item["kind"] for item in signals["hard_issues"]],
                         ["integrity", "conflict", "migration_conflict", "sync_failure", "workspace"])
        self.assertEqual(signals["hard_issues"][0]["target"], "resources")
        self.assertEqual([item["kind"] for item in signals["pending_decisions"]],
                         ["merge_candidate"])
        self.assertEqual(signals["pending_decisions"][0]["branch"], "experiment/validated-1")

        # Disabled/unavailable workspace registry is skipped gracefully without crashing overview.
        with patch.object(views, "workspaces", side_effect=RuntimeError("registry disabled")):
            degraded = views.load("overview", force=True)
        self.assertEqual([item["kind"] for item in degraded["overview_signals"]["hard_issues"]], ["integrity"])

        # Workspaces view attaches branch, project_monitor, and action_matrix via bridge.refresh_view.
        class ViewsProvider:
            def __init__(self, root: Path):
                self.project_root = root
                self.action_service = StubActionService()

            def load_view(self, view: str, *, force: bool = False) -> dict:
                with patch.object(views, "workspaces", return_value=monitor_payload):
                    return views.load(view, force=force)

        bridge = WebDashboardBridge(ViewsProvider(self.root))
        ws_reply = bridge.refresh_view("workspaces", force=True)
        self.assertTrue(ws_reply["ok"])
        ws_snapshot = ws_reply["data"]["snapshot"]
        self.assertEqual(ws_snapshot["branch"], "main")
        self.assertEqual(ws_snapshot["project_monitor"], monitor_payload)
        self.assertEqual(ws_snapshot["action_matrix"]["state"]["state_token"], "tok-1")
        self.assertNotIn("actions", ws_snapshot["action_matrix"])
        self.assertNotIn("status_glossary", ws_snapshot)
        self.assertNotIn("research", ws_snapshot)

        st_reply = bridge.refresh_view("settings", force=True)
        self.assertTrue(st_reply["ok"])
        self.assertNotIn("action_matrix", st_reply["data"]["snapshot"])

        ov_reply = bridge.refresh_view("overview", force=True)
        self.assertTrue(ov_reply["ok"])
        self.assertIn("overview_signals", ov_reply["data"]["snapshot"])

    def test_bridge_load_events_returns_lazy_events_and_validates_limit(self) -> None:
        provider = FakeProvider(self.root)
        bridge = WebDashboardBridge(provider)
        reply = bridge.load_events(2)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["data"]["count"], 2)
        self.assertEqual(len(reply["data"]["events"]), 2)
        invalid = bridge.load_events("bad")
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error"]["code"], "invalid_parameters")

    def test_diagnostic_export_rejects_path_components(self) -> None:
        bridge = WebDashboardBridge(FakeProvider(self.root))
        result = bridge.export_diagnostics("../diagnostics.zip")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "invalid_path")

    def test_bridge_rejects_invalid_structured_parameters(self) -> None:
        bridge = WebDashboardBridge(FakeProvider(self.root))
        self.assertEqual(bridge.refresh_software_delivery(None)["error"]["code"], "invalid_parameters")


class WebDashboardIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_page_switch_starts_independent_requests_and_ignores_stale_response(self):
        path = str(asset_root() / "app.js")
        script = "const sourcePath=" + json.dumps(path) + ";\n" + r"""
          const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
          let source=fs.readFileSync(sourcePath,'utf8').replace(/^import .*;\s*$/gm,'').replace(/initialize\(\);\s*$/,'');
          const pending=new Map(),calls=[],renders=[],button={disabled:false,focus(){throw Error('stale focus');}};
          const context={console,assert,Map,Set,URLSearchParams,setTimeout,clearTimeout,
            matchMedia:()=>({matches:false}),loadLanguage:()=> 'zh',createWorkspacePage:()=>({}),
            document:{querySelector:()=>button,activeElement:{id:'other'},body:{}},
            window:{pywebview:{api:{refresh_view(view){calls.push(view);return new Promise(resolve=>pending.set(view,resolve));}}}},
            pending,calls,renders,button};
          const checks=String.raw`
            (async()=>{
              connected=true;render=()=>renders.push(state.page);
              state.page='search';const searchRequest=refresh();
              state.page='workspaces';const workspacesRequest=refresh();
              assert.equal(calls.join(','),'search,workspaces');
              pending.get('workspaces')({ok:true,data:{snapshot:{branch:'main'},state_token:'workspaces-token',changed_sections:['branch']}});
              await workspacesRequest;
              assert.equal(button.disabled,false);
              assert.equal(snapshots.get('workspaces').snapshot_revision,'workspaces-token');
              pending.get('search')({ok:true,data:{snapshot:{branch:'old-search'},state_token:'search-token',changed_sections:['branch']}});
              await searchRequest;
              assert.equal(snapshots.get('workspaces').snapshot_revision,'workspaces-token');
              assert.equal(renders.join(','),'workspaces');
              assert.equal(snapshots.get('search').snapshot.branch,'old-search');
              state.page='search';const one=refresh();const two=refresh();
              assert.equal(calls.filter(x=>x==='search').length,2);
              pending.get('search')({ok:true,data:{snapshot:{branch:'new-search'},state_token:'new-token',changed_sections:['branch']}});
              await Promise.all([one,two]);
              assert.equal(requests.size,0);
            })();`;
          (async()=>{await vm.runInNewContext(source+'\n'+checks,context);})().catch(error=>{console.error(error);process.exitCode=1;});
        """
        subprocess.run(["node", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_overview_collapsible_signals_and_current_chapter_behavior(self):
        path = str(asset_root() / "app.js")
        script = "const sourcePath=" + json.dumps(path) + ";\n" + r"""
          const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
          let source=fs.readFileSync(sourcePath,'utf8').replace(/^import .*;\s*$/gm,'').replace(/initialize\(\);\s*$/,'');
          const signalEls=[], stageEls=[], targetEls=[];
          const holder={chapterEl:null};
          const context={
            console,assert,Map,Set,URLSearchParams,setTimeout,clearTimeout,
            signalEls,stageEls,targetEls,holder,
            esc:s=>String(s??''),
            filterRecords:x=>x,paginate:x=>({items:x}),searchRecords:x=>({items:x}),
            dispositionCode:()=>'',archiveStatusCode:()=>'',mergeStatusCode:()=>'',
            ARCHIVE_STATUSES:[],MERGE_STATUSES:[],DISPOSITIONS:{},
            renderResourceView:()=>'',resourceDetails:()=>'',bindResourceActions:()=>{},
            glossaryText:(_s,i)=>i,
            loadLanguage:()=>'zh',saveLanguage:x=>x,
            createWorkspacePage:()=>({render:()=>{},bind:()=>{}}),workspaceSummary:()=>'',
            matchMedia:()=>({matches:false}),
            document:{
              querySelector:()=>null,
              getElementById:id=>(id==='overview-current-chapter'?holder.chapterEl:null),
              querySelectorAll:q=>{
                if(q==='details[data-signal-key]') return signalEls;
                if(q==='details[data-stage-id]') return stageEls;
                if(q==='[data-signal-target]') return targetEls;
                return [];
              },
              activeElement:{},body:{},
            },
            window:{pywebview:{api:{}}},
          };
          const checks=String.raw`
            assert.equal(state.signalOpen.size, 0);
            assert.equal(state.stageOpen.size, 0);
            const calmHtml = overviewSignalsCard({overview_signals:{hard_issues:[],pending_decisions:[]}});
            assert.ok(calmHtml.includes('signal-strip signal-clear'));
            assert.ok(!calmHtml.includes('<details'));

            const populatedSnap = {
              overview_signals:{
                hard_issues:[{kind:'integrity',title:'Missing',reasons:['missing_file'],target:'resources'}],
                pending_decisions:[{kind:'revision',title:'Chapter 2',revision:'Rev',summary:'Sum',occurred_at:'2026-01-01',target:'overview'}],
              },
              research:{stages:{
                current:{stage_id:'stage-2',sequence:2,title:'Web',status:'active',started_at:'2026-02-01',goal:'Goal 2',materials:[],explorations:[],revisions:[]},
                items:[{stage_id:'stage-2',sequence:2,title:'Web',status:'active',started_at:'2026-02-01',goal:'Goal 2',materials:[],explorations:[],revisions:[]}],
                unassigned_materials:[],unassigned_explorations:[],
              }},
            };
            state.snapshot = populatedSnap;
            const alertHtml = overviewSignalsCard(populatedSnap);
            assert.ok(alertHtml.includes('<details class="signal-strip signal-alert" data-signal-key="hard_issues" >'));
            assert.ok(alertHtml.includes('<details class="signal-strip signal-alert" data-signal-key="pending_decisions" >'));

            const chapHtml = overviewChapters(populatedSnap);
            assert.equal(state.stageOpen.size, 0);
            assert.ok(chapHtml.includes('<details id="overview-current-chapter" class="stage-card current" data-stage-id="stage-2" >'));

            const hardDet = {open:false, dataset:{signalKey:'hard_issues'}, listeners:new Map(), addEventListener(t,f){this.listeners.set(t,f);}};
            const stageDet = {open:false, dataset:{stageId:'stage-2'}, listeners:new Map(), addEventListener(t,f){this.listeners.set(t,f);}};
            const revBtn = {dataset:{signalTarget:'overview', signalKind:'revision'}};
            signalEls.push(hardDet);
            stageEls.push(stageDet);
            targetEls.push(revBtn);
            holder.chapterEl = {open:false, scrolled:null, scrollIntoView(opts){this.scrolled=opts;}};
            bindDynamic(populatedSnap);

            hardDet.open = true;
            hardDet.listeners.get('toggle')();
            assert.equal(state.signalOpen.has('hard_issues'), true);
            assert.ok(overviewSignalsCard(populatedSnap).includes('data-signal-key="hard_issues" open>'));

            hardDet.open = false;
            hardDet.listeners.get('toggle')();
            assert.equal(state.signalOpen.has('hard_issues'), false);

            stageDet.open = true;
            stageDet.listeners.get('toggle')();
            assert.equal(state.stageOpen.has('stage-2'), true);
            stageDet.open = false;
            stageDet.listeners.get('toggle')();
            assert.equal(state.stageOpen.has('stage-2'), false);

            revBtn.onclick();
            assert.equal(state.stageOpen.has('stage-2'), true);
            assert.equal(holder.chapterEl.open, true);
            assert.deepEqual(holder.chapterEl.scrolled, {behavior:'smooth', block:'start'});
          `;
          vm.runInNewContext(source+'\n'+checks,context);
        """
        subprocess.run(["node", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_overview_hides_status_strip_shows_three_metrics_and_routes_all_chapters(self):
        app_path = asset_root() / "app.js"
        subprocess.run(["node", "--check", str(app_path)], check=True)
        script = "const sourcePath=" + json.dumps(str(app_path)) + ";\n" + r"""
          const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
          let source=fs.readFileSync(sourcePath,'utf8').replace(/^import .*;\s*$/gm,'').replace(/initialize\(\);\s*$/,'');
          const stripEl={className:'',innerHTML:'',textContent:''};
          const contentEl={innerHTML:'',querySelectorAll:()=>[]};
          const navEl={dataset:{},innerHTML:'',querySelectorAll:()=>[]};
          const settingsBtn={classList:{toggle:()=>{}},setAttribute:()=>{}};
          const settingsLabel={textContent:''};
          const refreshBtn={disabled:false};
          const pageTitle={textContent:''};
          const allChaptersBtn={listeners:new Map(),addEventListener(t,f){this.listeners.set(t,f);}};
          const els={
            '#status-strip':stripEl,'#content':contentEl,'#navigation':navEl,
            '#settings-button':settingsBtn,'#settings-label':settingsLabel,
            '#refresh-button':refreshBtn,'#page-title':pageTitle,
            '#overview-all-chapters':allChaptersBtn,
          };
          const context={
            console,assert,Map,Set,URLSearchParams,setTimeout,clearTimeout,
            stripEl,contentEl,allChaptersBtn,
            esc:s=>String(s??''),
            filterRecords:x=>x,paginate:x=>({items:x,page:1,pages:1}),
            searchRecords:rows=>({items:rows,scoped:rows,archive:'unarchived',merge:'all',archiveOptions:['unarchived','all'],mergeOptions:['all']}),
            dispositionCode:()=>'',archiveStatusCode:()=>'unarchived',mergeStatusCode:()=>'all',
            ARCHIVE_STATUSES:{},MERGE_STATUSES:{},DISPOSITIONS:{},
            renderResourceView:()=>'',resourceDetails:()=>'',bindResourceActions:()=>{},
            glossaryText:(_s,i)=>i,
            loadLanguage:()=>'zh-CN',saveLanguage:x=>x,
            createWorkspacePage:()=>({show:()=>{},leave:()=>{}}),
            workspaceSummary:m=>'WS_SUMMARY:'+(m?.workflows?.length||0),
            matchMedia:()=>({matches:false}),
            document:{
              querySelector:q=>els[q]||null,
              getElementById:id=>els['#'+id]||null,
              querySelectorAll:()=>[],
              activeElement:{},body:{},
            },
            window:{pywebview:{api:{}},scrollY:0},
            requestAnimationFrame:()=>{},
          };
          const checks=String.raw`
            const snap={
              branch:'main',
              catalog_items:[{item_id:'1'}],
              catalog_relations:[{relation_id:'r1'}],
              attempts:[{attempt_id:'a1'}],
              attempt:{state:'active'},
              health:{status:'passed',events:5},
              overview_signals:{hard_issues:[],pending_decisions:[]},
              project_monitor:{workflows:[{workflow_id:'main',status:'open'}]},
              research:{stages:{current:null,items:[{stage_id:'s1',sequence:1,title:'Past',status:'completed'}]}},
              context:{project_profile:{description:'desc',big_goal:'goal'},overview_state:{judgment:'j',breakpoint:'b',next_steps:[]}},
            };
            for (const p of ['overview','resources','search','settings']) {
              state.page = p;
              statusStrip(snap);
              assert.equal(stripEl.className, 'status-strip hidden');
              assert.equal(stripEl.innerHTML, '');
            }
            state.page = 'workspaces';
            statusStrip(snap);
            assert.equal(stripEl.className, 'status-strip workspaces-status');
            assert.equal(stripEl.innerHTML, 'WS_SUMMARY:1');

            // Loading branch (!s) also keeps #status-strip hidden outside workspaces.
            snapshots.clear();
            state.page = 'overview';
            render();
            assert.equal(stripEl.className, 'status-strip hidden');
            state.page = 'workspaces';
            render();
            assert.equal(stripEl.className, 'status-strip loading');

            // Overview renders 3 metric cards, Open workspaces fallback & explicit summary, no 当前任务, no 历史篇章, and #overview-all-chapters.
            state.page = 'overview';
            const ovHtml = overview(snap);
            assert.ok(ovHtml.includes('class="metrics metrics-three"'));
            assert.equal((ovHtml.match(/<article>/g) || []).length, 3);
            assert.ok(ovHtml.includes('资料索引'));
            assert.ok(ovHtml.includes('开放工作区'));
            assert.ok(ovHtml.includes('全部空闲'));
            assert.ok(!ovHtml.includes('探索尝试'));
            assert.ok(ovHtml.includes('系统健康'));
            assert.ok(!ovHtml.includes('当前任务'));
            assert.ok(!ovHtml.includes('历史篇章'));
            assert.ok(ovHtml.includes('id="overview-all-chapters"'));

            const ovWithWs = overview({...snap, workspace_summary:{open_count:3, active_task_count:2}});
            assert.ok(ovWithWs.includes('开放工作区'));
            assert.ok(ovWithWs.includes('<b class="">3</b>'));
            assert.ok(ovWithWs.includes('2 个活动任务'));

            // Search defaults to catalog, has 3 tabs (no exploration, no merge dropdown), and searchWorkspace opens task tab.
            assert.equal(state.selectedKind, 'catalog');
            state.selectedKind = 'exploration';
            const searchHtml = search({...snap, search_index:[], search_scopes:[]});
            assert.equal(state.selectedKind, 'catalog');
            assert.ok(searchHtml.includes('data-search-kind="catalog"'));
            assert.ok(searchHtml.includes('data-search-kind="stage"'));
            assert.ok(searchHtml.includes('data-search-kind="task"'));
            assert.ok(!searchHtml.includes('data-search-kind="exploration"'));
            assert.ok(!searchHtml.includes('search-merge-status'));
            assert.ok(searchHtml.includes('搜索资料、篇章或任务…'));

            snapshots.set('search', {snapshot:{...snap, search_index:[], search_scopes:[]}, snapshot_revision:'t2', time:'2026-11-24T00:00:00Z'});
            searchWorkspace('wf-1', false);
            assert.equal(state.page, 'search');
            assert.equal(state.selectedKind, 'task');
            state.page = 'overview';
            state.selectedWorkspace = '';

            // Clicking #overview-all-chapters routes to search page -> stage tab.
            snapshots.set('overview', {snapshot:snap, snapshot_revision:'t1', time:'2026-11-24T00:00:00Z'});
            state.searchPage = 3;
            bindDynamic(snap);
            allChaptersBtn.listeners.get('click')();
            assert.equal(state.page, 'search');
            assert.equal(state.selectedKind, 'stage');
            assert.equal(state.searchPage, 1);
          `;
          vm.runInNewContext(source+'\n'+checks,context);
        """
        subprocess.run(["node", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_workspace_view_renders_per_workflow_lifecycle_for_main_and_explorations(self):
        state_bytes = (asset_root() / "state.js").read_bytes()
        state_url = "data:text/javascript;base64," + base64.b64encode(state_bytes).decode("ascii")
        ws_path = asset_root() / "workspace-view.js"
        subprocess.run(["node", "--check", str(ws_path)], check=True)
        ws_source = ws_path.read_text(encoding="utf-8").replace('"./state.js"', json.dumps(state_url))
        ws_url = "data:text/javascript;base64," + base64.b64encode(ws_source.encode("utf-8")).decode("ascii")
        script = f"""
          import assert from 'node:assert/strict';
          import {{createWorkspacePage}} from {json.dumps(ws_url)};
          const root = {{
            innerHTML: '',
            querySelector: () => ({{ addEventListener: () => {{}} }}),
            querySelectorAll: () => [],
          }};
          globalThis.document = {{ activeElement: null }};
          globalThis.window = {{ scrollX: 0, scrollY: 0, scrollTo: () => {{}} }};
          const l = (zh, _en) => zh;
          const page = createWorkspacePage({{ container: () => root, onSearch: () => {{}}, l, language: () => 'zh-CN' }});
          const monitor = {{
            workflows: [
              {{
                workflow_id: 'main', track: 'stable', branch: 'main', status: 'open',
                current_status: null, task_id: null, current_step: null, has_completed: true,
                dirty: false, issues: [],
                lifecycle_step: {{ key: 'idle', label: '空闲', index: 0, needs_recovery: false }},
              }},
              {{
                workflow_id: '20261124-005', track: 'experiment', topic: 'ux-refactor',
                branch: 'experiment/20261124-005-ux-refactor', status: 'open',
                current_status: 'active', task_id: '20261124-007', current_step: 'Implement cards',
                has_completed: false, dirty: true, issues: [],
                lifecycle_step: {{ key: 'progress-recorded', label: '进展已记录', index: 3, needs_recovery: false }},
              }},
              {{
                workflow_id: '20261124-006', track: 'experiment', topic: 'recover-exp',
                branch: 'experiment/20261124-006-recover', status: 'open',
                current_status: 'starting', task_id: '20261124-008', current_step: null,
                has_completed: false, dirty: false, issues: [],
                lifecycle_step: {{ key: 'starting', label: '周期已建立', index: 1, needs_recovery: true }},
              }},
              {{
                workflow_id: 'arch-1', track: 'experiment', topic: 'old',
                branch: 'archive/experiment/old', status: 'archived',
                lifecycle_step: null,
              }},
            ],
            conflicts: [], migration_conflicts: [], sync_failures: [],
          }};
          page.show(monitor, {{ state: {{ lifecycle_step: {{ key: 'idle', index: 0 }}, writer_lock: {{ status: 'idle' }} }} }}, 'main');
          const html = root.innerHTML;
          assert.ok(!html.includes('lifecycle-compact'));
          assert.ok(html.includes('workspace-lifecycle idle'));
          assert.ok(html.includes('实时周期：空闲'));
          assert.ok(html.includes('写锁空闲'));
          assert.ok(html.includes('上次任务已完成'));
          assert.ok(html.includes('20261124-007'));
          assert.ok(html.includes('Implement cards'));
          assert.ok(html.includes('<span class="current">进展已记录</span>'));
          assert.ok(html.includes('待恢复'));
          assert.ok(html.includes('<span class="current">周期已建立</span>'));

          // Active main workflow renders stale checkpoint warning and changed file count.
          page.show(
            {{ ...monitor, workflows: [{{ ...monitor.workflows[0], current_status: 'active', task_id: '20261124-009' }}] }},
            {{ state: {{
              lifecycle_step: {{ key: 'working', index: 2, warning: {{ next_action: 'report' }} }},
              active_task: {{ task_id: '20261124-009', current_step: 'Edit app' }},
              writer_lock: {{ status: 'active', command: 'report', pid: 42 }},
              changed_paths: ['app.js'],
              worktree_quiet_seconds: 3,
            }} }},
            'main'
          );
          assert.ok(root.innerHTML.includes('Checkpoint 已过期，请重新记录进展。'));
          assert.ok(root.innerHTML.includes('20261124-009'));
          assert.ok(root.innerHTML.includes('1 个文件'));
        """
        subprocess.run(["node", "--input-type=module", "-"], input=script, text=True, encoding="utf-8", check=True)

    def test_dashboard_command_and_legacy_modes_are_removed(self) -> None:
        parser = build_parser()
        with self.assertRaises(Exception):
            parser.parse_args(["dashboard"])

    def test_static_assets_are_local_es_modules_and_packaged(self) -> None:
        root = asset_root()
        for name in ("index.html", "styles.css", "settings.css", "app.js", "state.js", "i18n.js", "workspace-view.js", "resource-view.js"):
            self.assertTrue((root / name).is_file(), name)
        html = (root / "index.html").read_text(encoding="utf-8")
        script = (root / "app.js").read_text(encoding="utf-8")
        styles = (root / "styles.css").read_text(encoding="utf-8")
        settings_styles = (root / "settings.css").read_text(encoding="utf-8")
        workspace = (root / "workspace-view.js").read_text(encoding="utf-8")
        resource = (root / "resource-view.js").read_text(encoding="utf-8")
        self.assertIn('type="module"', html)
        self.assertNotIn("https://", html)
        self.assertIn('<h1 id="page-title">总览</h1>', html)
        self.assertIn("prefers-color-scheme", script)
        self.assertIn("location.hash.slice(1)", script)
        self.assertIn('"Working","Progress recorded"', workspace)
        self.assertIn('"工作中","进展已记录"', workspace)
        self.assertIn("Checkpoint is stale. Record progress again.", workspace)
        self.assertIn("Checkpoint 已过期，请重新记录进展。", workspace)
        self.assertIn("门禁已通过", workspace)
        self.assertNotIn("lifecycle-compact", workspace)
        self.assertIn("workspace-lifecycle", workspace)
        self.assertIn("workspace-lifecycle idle", workspace)
        self.assertIn("实时周期：空闲", workspace)
        self.assertIn("Live cycle: Idle", workspace)
        self.assertIn("workspace-lifecycle-meta", workspace)
        self.assertIn("attention-status clear workspace-alerts", workspace)
        self.assertIn('id="settings-button"', html)
        self.assertIn('href="settings.css"', html)
        self.assertIn('href="workflow-monitor-mark.svg"', html)
        self.assertIn('src="workflow-monitor-mark.svg"', html)
        self.assertNotIn('brand-mark"><i', html)
        self.assertIn('from "./i18n.js"', script)
        self.assertIn('from "./workspace-view.js"', script)
        for nav_item in (
            '["overview", "◫", "总览", "Overview"]',
            '["workspaces", "⑂", "工作区", "Workspaces"]',
            '["resources", "◇", "资料", "Resources"]',
            '["search", "⌕", "检索与历史", "History & Search"]',
        ):
            self.assertIn(nav_item, script)
        self.assertNotIn('["workflow",', script)
        self.assertNotIn('["research-stages",', script)
        self.assertIn("Search this workspace", workspace)
        self.assertNotIn("get_workflow_snapshot", workspace)
        self.assertIn("refresh_view", script)
        self.assertIn('data-workspace-row', workspace)
        self.assertIn("resource-health-bar", resource)
        self.assertIn('id="resource-search-input"', resource)
        self.assertIn('id="resource-issues-toggle"', resource)
        self.assertIn("data-open-resource-file", resource)
        self.assertIn("data-reveal-resource-file", resource)
        self.assertNotIn('workflow-back', script)
        self.assertNotIn("copy_workbench_items", script)
        self.assertNotIn("data-workbench-kind", script)
        self.assertNotIn("purpose-chips", script)
        self.assertNotIn("复制全部登记资料上下文", script)
        self.assertIn('data-theme=light', styles)
        self.assertIn("@media(max-width:720px)", settings_styles)
        self.assertIn(".settings-nav button{justify-content:flex-start", settings_styles)
        build_script = (Path(__file__).resolve().parents[3] / "scripts/build_windows_exe.py").read_text(encoding="utf-8")
        windows_entry = (Path(__file__).resolve().parents[3] / "project_hooks/ui/windows/main.py").read_text(encoding="utf-8")
        self.assertIn("project_hooks/ui/web/assets", build_script)
        self.assertIn('"PyQt5"', build_script)
        self.assertIn('"tkinter"', build_script)
        self.assertIn('"cryptography"', build_script)
        for mod in ("webview", "webview.platforms.edgechromium", "clr"):
            self.assertIn(f'"--hidden-import", "{mod}"', build_script)
        self.assertIn('"--python-option", "O"', build_script)
        self.assertNotIn("_hide_loader_window", windows_entry)
        self.assertNotIn("import tkinter", windows_entry)
        self.assertNotIn("launch_dashboard_mode", windows_entry)
        self.assertNotIn('args[0] == "dashboard"', windows_entry)

    def test_glossary_and_navigation_are_complete(self) -> None:
        self.assertEqual(len(STATUS_GLOSSARY), 8)
        self.assertFalse(any(section in {"决策 Decision", "外置工具 External tool"} for section, _ in STATUS_GLOSSARY))
        script = (asset_root() / "app.js").read_text(encoding="utf-8")
        self.assertNotIn('["diagnostics","', script)
        self.assertIn('disclosure("diagnostics"', script)
        self.assertIn('page: "overview"', script)
        self.assertIn('selectedKind: "catalog"', script)
        self.assertIn('SEARCH_KINDS = new Set(["catalog", "stage", "task"])', script)
        self.assertNotIn('["exploration",', script)
        self.assertIn("draftQuery", script)
        self.assertIn("committedQuery", script)
        self.assertNotIn('["search_statuses", "合并与归档状态", "Merge and archive status"]', script)
        self.assertIn('["catalog_status", "资料状态", "Resource status"]', script)
        self.assertIn('["catalog_meta", "路径与摘要", "Path & summary"]', script)
        self.assertIn('id="search-archive-status"', script)
        self.assertNotIn('id="search-merge-status"', script)
        self.assertNotIn('mergeStatusLabel', script)
        self.assertIn('id="search-clear-scope"', script)
        self.assertNotIn('id="search-branch"', script)
        self.assertIn('["occurred_at", "记录时间", "Recorded at"]', script)
        self.assertNotIn('["explain","?"', script)
        self.assertNotIn('["advanced","⋯"', script)
        self.assertIn('settingsSection: "language"', script)
        self.assertIn('["guides", l("参考指南", "Reference guides")]', script)
        self.assertIn('data-settings-section', script)
        self.assertIn('name="language"', script)

        self.assertIn('["about", l("关于", "About")]', script)
        self.assertIn("只读安全边界", script)
        self.assertIn("DawnDust", script)
        self.assertIn("https://github.com/DawnDust/workflow-monitor", script)
        self.assertIn("https://dawndust.github.io/workflow-monitor/", script)
        self.assertIn("security/advisories/new", script)
        self.assertIn('target="_blank" rel="noopener noreferrer"', script)
        self.assertIn('id="about-report-bug"', script)
        self.assertIn("build_identity", script)
        self.assertIn("display_version", script)
        self.assertIn("saveLanguage", script)
        self.assertIn('["summary", "摘要", "Summary"]', script)
        self.assertNotIn("knownStatus", script)
        self.assertIn("selectedKind", script)
        self.assertIn("compositionstart", script)
        self.assertIn("changed_sections", script)
        self.assertNotIn('i===0?"open"', script)
        self.assertIn("research?.stages", script)
        self.assertIn("Research Chapters", script)
        self.assertIn("stageOpen", script)
        self.assertIn("signalOpen", script)
        self.assertNotIn("stageExpansionInitialized", script)
        self.assertIn('<details id="overview-current-chapter" class="stage-card current" data-stage-id=', script)
        self.assertNotIn("if (current?.stage_id) state.stageOpen.add(current.stage_id);", script)
        self.assertIn("details[data-stage-id]", script)
        self.assertIn("details[data-signal-key]", script)
        self.assertIn("chapterEl.open = true;", script)
        self.assertIn("No active Research Chapter", script)
        self.assertNotIn("No past Research Chapters", script)
        self.assertNotIn("历史篇章", script)
        self.assertIn('id="overview-all-chapters"', script)
        self.assertIn("查看全部篇章 →", script)
        self.assertIn("View all chapters →", script)
        self.assertNotIn("research-map", script)
        self.assertNotIn("data-timeline-node", script)
        self.assertNotIn("<svg", script)
        self.assertNotIn("exploration-compare", script)
        self.assertNotIn("function comparison", script)
        self.assertIn("advancedOpen", script)
        self.assertNotIn("updateAdvanced", script)
        self.assertNotIn('disclosure("actions"', script)
        self.assertIn('invoke("load_events"', script)
        overview_source = script.split("function overview(s)", 1)[1].split("function dispositionLabel", 1)[0]
        advanced_source = script.split("function advanced(s)", 1)[1].split("function fillDisclosure", 1)[0]
        self.assertNotIn('l("验收门禁", "Verification gate")', overview_source)
        self.assertNotIn('l("字段来源", "Field sources")', overview_source)
        self.assertNotIn('l("当前任务"', overview_source)
        self.assertIn('l("资料索引"', overview_source)
        self.assertIn('l("开放工作区", "Open workspaces")', overview_source)
        self.assertNotIn('l("探索尝试"', overview_source)
        self.assertIn('l("系统健康"', overview_source)
        self.assertIn("metrics-three", script)
        self.assertNotIn("reviewCard", script)
        self.assertIn('l("项目描述", "Project description")', overview_source)
        self.assertIn('l("长期方向", "Long-term direction")', overview_source)
        self.assertIn("overviewSignalsCard(s)", overview_source)
        self.assertIn("overviewChapters(s)", overview_source)
        self.assertIn('disclosure("verification", l("验收门禁", "Verification gate")', advanced_source)
        self.assertIn('disclosure("field-sources", l("字段来源", "Field sources")', advanced_source)
        self.assertIn('state.settingsSection !== "advanced"', script)
        self.assertIn("selectedResourcePath", script)
        self.assertIn("resourceQuery", script)
        self.assertIn("resourceIssuesOnly", script)
        self.assertNotIn('id="search-catalog"', script)
        self.assertIn('invoke("open_resource_file"', script)
        self.assertIn('invoke("reveal_resource_file"', script)
        resource_script = (asset_root() / "resource-view.js").read_text(encoding="utf-8")
        self.assertIn("folder-list", resource_script)
        self.assertIn("resource-breadcrumbs", resource_script)
        self.assertIn("resourceDetails", script)
        self.assertIn("resource_index", resource_script)
        self.assertIn("data-folder-path", script)
        self.assertIn("data-open-resource", script)
        self.assertIn("x.work_summary", script)
        self.assertIn("current.material_count", script)
        self.assertIn("current.exploration_count", script)
        self.assertNotIn('panel("最近完成"', script)
        self.assertNotIn("最近完成：", script)

    def test_shared_dashboard_visual_styles_remain_after_workbench_retirement(self) -> None:
        html = (asset_root() / "index.html").read_text(encoding="utf-8")
        styles = (asset_root() / "dashboard-components.css").read_text(encoding="utf-8")
        self.assertIn('href="dashboard-components.css"', html)
        for selector in (
            ".lifecycle-steps", ".search-controls",
            ".disclosure", ".glossary", ".stage-card",
            ".signal-grid", ".signal-strip", ".signal-clear", ".signal-alert",
            ".resource-health-bar", ".resource-search-bar",
            ".scope-pill", ".search-tabs", ".status-strip.hidden", ".metrics.metrics-three",
            "#overview-all-chapters", ".workspace-lifecycle", ".workspace-lifecycle.idle",
            ".workspace-lifecycle-meta",
        ):
            self.assertIn(selector, styles)
        self.assertNotIn(".workbench-browser", styles)
        self.assertNotIn(".workbench-kind-sidebar", styles)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_frontend_state_helpers_without_browser(self) -> None:
        source = (asset_root() / "state.js").read_bytes()
        module_url = "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")
        script = f"""
          import {{filterRecords, paginate}} from {json.dumps(module_url)};
          const rows = filterRecords([{{title:'Alpha'}},{{title:'Beta'}}], 'alp', ['title']);
          const page = paginate(Array.from({{length: 21}}, (_, i) => i), 3, 10);
          if (rows.length !== 1 || page.items.length !== 1) process.exit(1);
        """
        subprocess.run(["node", "--input-type=module", "-e", script], check=True)

    def test_understanding_guide_and_build_notes_bridge(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        guide = root / "maintenance/RESEARCH_UNDERSTANDING_GUIDE.md"
        bridge = WebDashboardBridge(FakeProvider(root))
        self.assertFalse(bridge.ready()["data"]["research_understanding_guide_available"])
        self.assertEqual(bridge.open_research_understanding_guide()["error"]["code"], "missing_path")
        guide.parent.mkdir(exist_ok=True)
        guide.write_text("# Optional guide", encoding="utf-8")
        self.assertTrue(bridge.ready()["data"]["research_understanding_guide_available"])
        with patch("project_hooks.infrastructure.system.external_navigation.open_file_default") as opener:
            self.assertTrue(bridge.open_research_understanding_guide()["ok"])
            opener.assert_called_once_with(guide.resolve())
        with patch("project_hooks.infrastructure.system.external_navigation.open_file_default", side_effect=OSError("unavailable")):
            self.assertEqual(bridge.open_research_understanding_guide()["error"]["code"], "open_failed")
        with patch("project_hooks.infrastructure.system.build_notes.read_build_notes", return_value={"available":False,"markdown":"此构建未提供测试说明"}):
            self.assertFalse(bridge.get_test_build_notes()["data"]["available"])

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_search_archive_and_merge_filters_are_independent_and_intersect(self):
        source = (asset_root() / "state.js").read_bytes()
        url = "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")
        script = f"""
          import assert from 'node:assert/strict';
          import {{searchRecords,paginate,dispositionCode,archiveStatusCode,mergeStatusCode}} from {json.dumps(url)};
          const rows=[{{kind:'task',title:'Alpha',status_code:'unspecified'}},
            {{kind:'catalog',title:'Alpha old',status_code:'archived',status:'已归档',archive_status_code:'archived'}},
            {{kind:'catalog',title:'Alpha',status_code:'catalog_active',archive_status_code:'unarchived'}},
            {{kind:'catalog',title:'Beta',status_code:'catalog_missing',archive_status_code:'unarchived'}},
            {{kind:'exploration',title:'Alpha merged archived',archive_status_code:'archived',merge_status_code:'merged'}},
            {{kind:'exploration',title:'Beta merged active',archive_status_code:'unarchived',merge_status_code:'merged'}},
            {{kind:'exploration',title:'Beta pending archived',archive_status_code:'archived',merge_status_code:'pending_merge'}}];
          assert.equal(searchRecords(rows).hasCriteria,true);
          assert.equal(searchRecords(rows).items.length,2);
          assert.equal(searchRecords(rows).items[0].title,'Alpha');
          let result=searchRecords(rows,{{kind:'catalog'}});
          assert.equal(result.items.length,2);assert.equal(result.scoped.length,4);
          result=searchRecords(rows,{{kind:'catalog',archive:'archived'}});
          assert.equal(result.items.length,1);assert.equal(result.items[0].title,'Alpha old');assert.equal(result.hasCriteria,true);
          result=searchRecords(rows,{{kind:'exploration',archive:'all',merge:'merged'}});
          assert.equal(result.items.length,2);assert.equal(result.items.some(x=>x.title==='Alpha merged archived'),true);
          result=searchRecords(rows,{{kind:'exploration',archive:'archived',merge:'merged'}});
          assert.equal(result.items.length,1);assert.equal(result.items[0].title,'Alpha merged archived');
          result=searchRecords(rows,{{kind:'all',archive:'all',merge:'all',query:'alpha'}});
          assert.equal(result.items.length,4);assert.equal(result.scoped.length,4);
          assert.equal(searchRecords(rows,{{kind:'task',archive:'missing'}}).archive,'unarchived');
          assert.equal(searchRecords(rows,{{kind:'catalog',merge:'merged'}}).merge,'all');
          assert.equal(searchRecords(rows,{{kind:'stage',merge:'merged'}}).merge,'all');
          assert.equal(searchRecords(rows,{{kind:'task',merge:'merged'}}).merge,'all');
          assert.equal(searchRecords(rows,{{archive:'archived',merge:'merged',query:'不存在'}}).items.length,0);
          assert.equal(dispositionCode({{status:'archived'}}),'archived');
          assert.equal(archiveStatusCode({{status_code:'archived'}}),'archived');
          assert.equal(mergeStatusCode({{status_code:'pending_merge'}}),'pending_merge');
          assert.equal(paginate(result.items,9,10).page,1);
          assert.equal(searchRecords(rows,{{kind:'catalog',archive:'unarchived',query:'beta'}}).items[0].title,'Beta');
        """
        subprocess.run(["node", "--input-type=module", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_resource_issue_collection_excludes_spark_and_filters_entries(self):
        source = (asset_root() / "state.js").read_bytes()
        url = "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")
        script = f"""
          import assert from 'node:assert/strict';
          import {{collectResourceIssues, filterResourceEntries}} from {json.dumps(url)};
          const sparkFile = {{name:'idea.md',path:'resources/sparks/idea.md',entry_type:'file',registration:'unregistered',kind:'spark',exists:true}};
          const looseNote = {{name:'loose.md',title:'Loose Note',path:'resources/theory/loose.md',entry_type:'file',registration:'unregistered',kind:'theory',exists:true,tags:['draft']}};
          const missingFile = {{name:'lost.pdf',title:'Lost Paper',path:'resources/source/lost.pdf',entry_type:'file',registration:'registered',kind:'literature',exists:false,status:'missing'}};
          const validFile = {{name:'ok.md',title:'Valid Note',path:'resources/theory/ok.md',entry_type:'file',registration:'registered',kind:'theory',exists:true,summary:'Hamiltonian derivation'}};
          const badFolder = {{path:'resources/custom-unreg',name:'custom-unreg',label:'Custom',registration:'unregistered',exists:true,description:'Unregistered folder'}};
          const index = {{
            folders: [
              {{path:'resources',label:'资料',registration:'preset',exists:true}},
              {{path:'resources/sparks',label:'灵感',registration:'preset',kind:'spark',exists:true}},
              {{path:'resources/theory',label:'理论',registration:'preset',kind:'theory',exists:true}},
              badFolder,
            ],
            entries: {{
              'resources/sparks': [sparkFile],
              'resources/theory': [looseNote, validFile],
              'resources/source': [missingFile, looseNote],
            }},
          }};
          const issues = collectResourceIssues(index);
          assert.equal(issues.unregisteredFiles.length, 1);
          assert.equal(issues.unregisteredFiles[0].path, 'resources/theory/loose.md');
          assert.equal(issues.missingFiles.length, 1);
          assert.equal(issues.missingFiles[0].path, 'resources/source/lost.pdf');
          assert.equal(issues.unregisteredFolders.length, 1);
          assert.equal(issues.unregisteredFolders[0].path, 'resources/custom-unreg');
          assert.equal(issues.total, 3);

          const onlyIssues = filterResourceEntries(index, {{issuesOnly: true}});
          assert.equal(onlyIssues.length, 3);
          assert.equal(onlyIssues.some(x => x.kind === 'spark'), false);
          assert.equal(filterResourceEntries(index, {{query: 'hamiltonian'}}).map(x => x.path).join(','), 'resources/theory/ok.md');
          assert.equal(filterResourceEntries(index, {{query: 'draft', issuesOnly: true}}).map(x => x.path).join(','), 'resources/theory/loose.md');
          assert.equal(filterResourceEntries(index, {{query: 'idea.md'}}).map(x => x.path).join(','), 'resources/sparks/idea.md');
        """
        subprocess.run(["node", "--input-type=module", "-e", script], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_language_preference_helpers_are_local_and_safe(self) -> None:
        source = (asset_root() / "i18n.js").read_bytes()
        module_url = "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")
        script = f"""
          import {{loadLanguage, saveLanguage}} from {json.dumps(module_url)};
          const values = new Map();
          const storage = {{getItem:k => values.get(k), setItem:(k,v) => values.set(k,v)}};
          if (loadLanguage(storage) !== 'zh-CN') process.exit(1);
          if (saveLanguage('en', storage) !== 'en' || loadLanguage(storage) !== 'en') process.exit(2);
          if (saveLanguage('fr', storage) !== 'zh-CN') process.exit(3);
          const broken = {{getItem:() => {{throw new Error('blocked')}}, setItem:() => {{throw new Error('blocked')}}}};
          if (loadLanguage(broken) !== 'zh-CN' || saveLanguage('en', broken) !== 'en') process.exit(4);
        """
        subprocess.run(["node", "--input-type=module", "-e", script], check=True)


if __name__ == "__main__":
    unittest.main()
