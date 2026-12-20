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
from project_hooks.ui.web.projections import web_snapshot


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
    def test_dashboard_assets_include_read_only_research_attention_card(self) -> None:
        script = (Path(__file__).parents[3] / "project_hooks" / "ui" / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        styles = (Path(__file__).parents[3] / "project_hooks" / "ui" / "web" / "assets" / "dashboard-components.css").read_text(encoding="utf-8")
        self.assertIn("function catalogHealthCard(s)", script)
        self.assertIn("function activeTaskAndWorkspacesCard(s)", script)
        self.assertIn("function recentTasksCard(s)", script)
        self.assertIn("function renderDbRebuildBanner(s)", script)
        self.assertIn("全部资料已登记", script)
        self.assertIn("unregistered_commands", script)
        self.assertIn("missing_commands", script)
        self.assertIn("ack_command", script)
        self.assertIn("reconcile_command", script)
        self.assertIn('data-open-folder="resources"', script)
        self.assertIn("catalog-health-card", styles)
        self.assertNotIn("function attentionStatus(", script)
        self.assertNotIn("function attentionCard(", script)
        self.assertNotIn("function overviewSignalsCard(", script)
        self.assertNotIn("function overviewChapters(", script)
        self.assertNotIn("project_profile", script)
        self.assertNotIn("stageOpen", script)

    def test_dashboard_assets_show_optional_physics_roadmap_entry(self) -> None:
        script = (Path(__file__).parents[3] / "project_hooks" / "ui" / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("guidesSettings", script)
        self.assertNotIn("physics_roadmap_available", script)
        self.assertNotIn("research_understanding_guide_available", script)
        self.assertNotIn("open_physics_research_roadmap", script)
        self.assertNotIn("open_research_understanding_guide", script)
        self.assertNotIn("glossaryText", script)
        self.assertNotIn('["explain",', script)
        self.assertIn('["language", l("语言", "Language")]', script)
        self.assertIn('["advanced", l("高级查看", "Advanced")]', script)
        self.assertIn('["about", l("关于", "About")]', script)

    def test_web_snapshot_does_not_mutate_source(self) -> None:
        source = sample_snapshot()
        source.pop("search_index", None)
        original = copy.deepcopy(source)
        projected = web_snapshot(source)
        self.assertEqual(source, original)
        self.assertNotIn("research", projected)
        self.assertNotIn("status_glossary", projected)
        self.assertNotIn("search_index", projected)

    def test_web_snapshot_scopes_projections_by_view(self) -> None:
        source = sample_snapshot()
        source.pop("search_index", None)
        ov = web_snapshot(source, view="overview")
        self.assertNotIn("research", ov)
        self.assertNotIn("status_glossary", ov)
        self.assertNotIn("search_index", ov)
        ws = web_snapshot({"branch": "main"}, view="workspaces")
        self.assertNotIn("research", ws)
        self.assertNotIn("status_glossary", ws)
        self.assertNotIn("search_index", ws)
        st = web_snapshot({"branch": "main", "events": [], "events_count": 4}, view="settings")
        self.assertNotIn("research", st)
        self.assertNotIn("status_glossary", st)
        self.assertNotIn("search_index", st)
        rs = web_snapshot({"branch": "main", "catalog_items": []}, view="resources")
        self.assertNotIn("research", rs)
        self.assertNotIn("status_glossary", rs)
        self.assertNotIn("search_index", rs)

class WebDashboardBridgeTests(unittest.TestCase):
    def test_slow_search_does_not_block_another_page(self):
        entered, release, workflow_done = threading.Event(), threading.Event(), threading.Event()
        provider = FakeProvider(self.root)
        def load(view, *, force=False):
            if view == "resources":
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test did not release resources")
            return {"branch": view}
        provider.load_view = load
        bridge = WebDashboardBridge(provider)
        responses = {}
        def workspaces():
            responses["workspaces"] = bridge.refresh_view("workspaces")
            workflow_done.set()
        slow = threading.Thread(target=lambda: responses.update(resources=bridge.refresh_view("resources")))
        fast = threading.Thread(target=workspaces)
        slow.start()
        try:
            self.assertTrue(entered.wait(2))
            fast.start()
            self.assertTrue(workflow_done.wait(2), "workspaces waited for the unrelated resources request")
            self.assertNotIn("resources", responses)
        finally:
            release.set()
            slow.join(5)
            if fast.ident is not None:
                fast.join(5)
        self.assertTrue(responses["workspaces"]["ok"])
        self.assertTrue(responses["resources"]["ok"])
        self.assertEqual(bridge.refresh_view("search")["error"]["code"], "invalid_parameters")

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
            failure = bridge.refresh_view("resources")
            self.assertIsNone(failure["data"]["snapshot"])
            self.assertEqual(bridge.refresh_view("search")["error"]["code"], "invalid_parameters")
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
                self.database_path = root / "maintenance" / "project.db"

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
                         ["sync_failure", "workspace"])
        self.assertEqual([item["kind"] for item in signals["pending_decisions"]],
                         ["merge_candidate"])
        self.assertEqual(signals["pending_decisions"][0]["branch"], "experiment/validated-1")

        # Disabled/unavailable workspace registry is skipped gracefully without crashing overview.
        with patch.object(views, "workspaces", side_effect=RuntimeError("registry disabled")):
            degraded = views.load("overview", force=True)
        self.assertEqual(degraded["overview_signals"]["hard_issues"], [])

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
          const bannerEl={className:'db-rebuild-banner hidden',innerHTML:''};
          const context={
            console,assert,Map,Set,URLSearchParams,setTimeout,clearTimeout,
            bannerEl,
            esc:s=>String(s??'').replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'})[c]),
            paginate:x=>({items:x,page:1,pages:1}),
            copyText:async()=>true,
            formatElapsed:s=>`${s}s`,
            renderCopyButton:(cmd,label)=>`<button data-copy-text="${cmd}">${label}</button>`,
            renderResourceView:()=>'',resourceDetails:()=>'',
            loadLanguage:()=>'zh-CN',saveLanguage:x=>x,
            createWorkspacePage:()=>({show:()=>{},leave:()=>{}}),workspaceSummary:()=>'',
            matchMedia:()=>({matches:false}),
            document:{
              querySelector:q=>(q==='#db-rebuild-banner'?bannerEl:null),
              getElementById:()=>null,
              querySelectorAll:()=>[],
              activeElement:{},body:{},
            },
            window:{pywebview:{api:{}}},
          };
          const checks=String.raw`
            // 1. Clean green catalog health card (with acknowledged_missing_count note)
            const greenHtml = catalogHealthCard({
              catalog_items:[{item_id:'1'}],
              catalog_health:{all_registered:true,registered_count:6,unregistered_files:[],missing_files:[],acknowledged_missing_count:2},
            });
            assert.ok(greenHtml.includes('catalog-health-card healthy'));
            assert.ok(greenHtml.includes('全部资料已登记 (6 份)'));
            assert.ok(greenHtml.includes('另有 2 份历史缺失文件已确认忽略'));
            assert.ok(greenHtml.includes('data-open-folder="resources"'));

            // 2. Warning card (unregistered files only) with catalog add copy command
            const warnHtml = catalogHealthCard({
              catalog_health:{
                all_registered:false,registered_count:2,
                unregistered_files:['resources/notes/new.md'],
                unregistered_commands:[{path:'resources/notes/new.md',kind:'other',command:'workflow-monitor catalog add resources/notes/new.md'}],
                missing_files:[],missing_commands:[],
              },
            });
            assert.ok(warnHtml.includes('catalog-health-card warning'));
            assert.ok(warnHtml.includes('resources/notes/new.md'));
            assert.ok(warnHtml.includes('data-copy-text="workflow-monitor catalog add resources/notes/new.md"'));

            // 3. Danger card (missing files) with ack_command + reconcile_command copy buttons
            const dangerHtml = catalogHealthCard({
              catalog_health:{
                all_registered:false,registered_count:2,
                unregistered_files:[],
                missing_files:['resources/source/lost.pdf'],
                missing_commands:[{
                  path:'resources/source/lost.pdf',item_id:'p1',
                  ack_command:'workflow-monitor catalog ack-missing p1',
                  reconcile_command:'workflow-monitor catalog reconcile',
                }],
              },
            });
            assert.ok(dangerHtml.includes('catalog-health-card danger'));
            assert.ok(dangerHtml.includes('data-copy-text="workflow-monitor catalog ack-missing p1"'));
            assert.ok(dangerHtml.includes('data-copy-text="workflow-monitor catalog reconcile"'));

            // 4. db_needs_rebuild banner is non-blocking and renders copy button
            renderDbRebuildBanner({db_needs_rebuild:false});
            assert.equal(bannerEl.className, 'db-rebuild-banner hidden');
            assert.equal(bannerEl.innerHTML, '');
            renderDbRebuildBanner({db_needs_rebuild:true,db_reason:'journal_mismatch',remediation_command:'workflow-monitor db rebuild'});
            assert.equal(bannerEl.className, 'db-rebuild-banner');
            assert.ok(bannerEl.innerHTML.includes('workflow-monitor db rebuild'));
            assert.ok(bannerEl.innerHTML.includes('data-copy-text="workflow-monitor db rebuild"'));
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
          const bannerEl={className:'db-rebuild-banner hidden',innerHTML:''};
          const contentEl={innerHTML:'',querySelectorAll:()=>[]};
          const navEl={dataset:{},innerHTML:'',querySelectorAll:()=>[]};
          const refreshBtn={disabled:false};
          const pageTitle={textContent:''};
          const openWsBtn={listeners:new Map(),addEventListener(t,f){this.listeners.set(t,f);}};
          const openResBtn={listeners:new Map(),addEventListener(t,f){this.listeners.set(t,f);}};
          const els={
            '#status-strip':stripEl,'#db-rebuild-banner':bannerEl,'#content':contentEl,'#navigation':navEl,
            '#refresh-button':refreshBtn,'#page-title':pageTitle,
            '#overview-open-workspaces':openWsBtn,'#overview-open-resources':openResBtn,
          };
          const context={
            console,assert,Map,Set,URLSearchParams,setTimeout,clearTimeout,
            stripEl,bannerEl,contentEl,openWsBtn,openResBtn,
            esc:s=>String(s??''),
            paginate:x=>({items:x,page:1,pages:1}),
            copyText:async()=>true,
            formatElapsed:s=>`${s}s`,
            renderCopyButton:(cmd,label)=>`<button data-copy-text="${cmd}">${label}</button>`,
            renderResourceView:()=>'RESOURCE_VIEW',resourceDetails:()=>'',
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
          };
          const checks=String.raw`
            const snap={
              branch:'main',
              catalog_items:[{item_id:'1'}],
              catalog_health:{all_registered:false,registered_count:1,unregistered_files:['resources/a.md'],missing_files:[],unregistered_commands:[{path:'resources/a.md',command:'wm catalog add resources/a.md'}]},
              active_task:{task_id:'t-1',scope:'Slim UI',status:'blocked',branch:'main',elapsed_seconds:125,changed_paths_count:2,changed_paths:['app.js','styles.css'],blocker:'Need test fix',remediation_commands:['workflow-monitor task resume']},
              workspace_summary:{managed_count:4,external_count:1,open_count:3,active_task_count:1,blocked_count:1,stale_count:2},
              recent_tasks:[{task_id:'t-0',time:'2026-12-20 12:00',branch:'main',kind:'stable',result:'completed',summary:'Cleaned docs'}],
              project_monitor:{workflows:[{workflow_id:'main',status:'open'}]},
              db_needs_rebuild:true,db_reason:'missing',remediation_command:'workflow-monitor db rebuild',
            };
            assert.equal(pages.length, 4);
            assert.deepEqual(pages.map(p=>p[0]), ['overview','workspaces','resources','settings']);

            for (const p of ['overview','resources','settings']) {
              state.page = p;
              statusStrip(snap);
              assert.equal(stripEl.className, 'status-strip hidden');
              assert.equal(stripEl.innerHTML, '');
            }
            state.page = 'workspaces';
            statusStrip(snap);
            assert.equal(stripEl.className, 'status-strip workspaces-status');
            assert.equal(stripEl.innerHTML, 'WS_SUMMARY:1');

            // Overview keeps rendering data even while db_needs_rebuild banner is active
            state.page = 'overview';
            snapshots.set('overview', {snapshot:snap, snapshot_revision:'t1', time:'2026-12-20T00:00:00Z'});
            render();
            assert.equal(bannerEl.className, 'db-rebuild-banner');
            assert.ok(contentEl.innerHTML.includes('catalog-health-card warning'));
            assert.ok(contentEl.innerHTML.includes('Slim UI'));
            assert.ok(contentEl.innerHTML.includes('125s'));
            assert.ok(contentEl.innerHTML.includes('Need test fix'));
            assert.ok(contentEl.innerHTML.includes('workflow-monitor task resume'));
            assert.ok(contentEl.innerHTML.includes('Cleaned docs'));
            assert.ok(!contentEl.innerHTML.includes('Research Attention'));
            assert.ok(!contentEl.innerHTML.includes('当前研究篇章'));

            // Quick jumps route cleanly
            bindDynamic(snap);
            openWsBtn.listeners.get('click')();
            assert.equal(state.page, 'workspaces');
            state.page = 'overview';
            openResBtn.listeners.get('click')();
            assert.equal(state.page, 'resources');
            assert.equal(state.resourceIssuesOnly, true);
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
        for name in ("index.html", "styles.css", "dashboard-components.css", "settings.css", "app.js", "state.js", "i18n.js", "workspace-view.js", "resource-view.js"):
            self.assertTrue((root / name).is_file(), name)
        html = (root / "index.html").read_text(encoding="utf-8")
        script = (root / "app.js").read_text(encoding="utf-8")
        styles = (root / "styles.css").read_text(encoding="utf-8")
        settings_styles = (root / "settings.css").read_text(encoding="utf-8")
        comp_styles = (root / "dashboard-components.css").read_text(encoding="utf-8")
        workspace = (root / "workspace-view.js").read_text(encoding="utf-8")
        resource = (root / "resource-view.js").read_text(encoding="utf-8")
        self.assertIn('type="module"', html)
        self.assertNotIn("https://", html)
        self.assertNotIn("https://", styles)
        self.assertNotIn("https://", comp_styles)
        self.assertIn('<h1 id="page-title">概览</h1>', html)
        self.assertIn('id="db-rebuild-banner"', html)
        self.assertNotIn('id="settings-button"', html)
        self.assertIn("prefers-color-scheme", script)
        self.assertIn("location.hash.slice(1)", script)
        self.assertIn('"Working", "Progress recorded"', workspace)
        self.assertIn('"工作中", "进展已记录"', workspace)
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
        self.assertIn('href="settings.css"', html)
        self.assertIn('href="workflow-monitor-mark.svg"', html)
        self.assertIn('src="workflow-monitor-mark.svg"', html)
        self.assertNotIn('brand-mark"><i', html)
        self.assertIn('from "./i18n.js"', script)
        self.assertIn('from "./workspace-view.js"', script)
        for nav_item in (
            '["overview", "◫", "概览", "Overview"]',
            '["workspaces", "⑂", "工作区", "Workspaces"]',
            '["resources", "◇", "资料", "Resources"]',
            '["settings", "⚙", "设置", "Settings"]',
        ):
            self.assertIn(nav_item, script)
        self.assertNotIn('["search",', script)
        self.assertNotIn('["workflow",', script)
        self.assertNotIn('["research-stages",', script)
        self.assertNotIn("Search this workspace", workspace)
        self.assertNotIn("搜索此工作区", workspace)
        self.assertNotIn("get_workflow_snapshot", workspace)
        self.assertNotIn('"state update"', workspace)
        self.assertIn("report --current-step ...", workspace)
        self.assertIn('id="show-build-notes" class="copy-btn"', script)
        self.assertIn('snapshots.get("overview")?.snapshot', script)
        self.assertIn("open_folder", script)
        self.assertIn("data-open-folder", workspace)
        self.assertIn("refresh_view", script)
        self.assertIn("data-workspace-row", workspace)
        self.assertIn("resource-health-bar", resource)
        self.assertIn("resource-ignore-note", resource)
        self.assertIn('id="resource-search-input"', resource)
        self.assertIn('id="resource-issues-toggle"', resource)
        self.assertIn("data-open-resource-file", resource)
        self.assertIn("data-reveal-resource-file", resource)
        # No .stage-* CSS leftovers
        for css_or_js in (comp_styles, styles, settings_styles, workspace, script):
            self.assertNotIn("stage-card", css_or_js)
            self.assertNotIn("stage-list", css_or_js)
            self.assertNotIn("stage-heading", css_or_js)
            self.assertNotIn("stage-body", css_or_js)
            self.assertNotIn("stage-records", css_or_js)
        self.assertIn("data-theme=light", styles)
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
        script = (asset_root() / "app.js").read_text(encoding="utf-8")
        state_script = (asset_root() / "state.js").read_text(encoding="utf-8")
        resource_script = (asset_root() / "resource-view.js").read_text(encoding="utf-8")
        self.assertIn('page: "overview"', script)
        self.assertIn('settingsSection: "language"', script)
        self.assertIn('["language", l("语言", "Language")]', script)
        self.assertIn('["advanced", l("高级查看", "Advanced")]', script)
        self.assertIn('["about", l("关于", "About")]', script)
        self.assertNotIn('["guides",', script)
        self.assertNotIn('["explain",', script)
        self.assertIn('disclosure("verification", l("验收门禁", "Verification gate")', script)
        self.assertIn('disclosure("field-sources", l("字段来源", "Field sources")', script)
        self.assertIn('disclosure("runtime",', script)
        self.assertIn('disclosure("diagnostics",', script)
        self.assertIn('disclosure("events",', script)
        self.assertIn('invoke("load_events"', script)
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
        self.assertIn("copyText", state_script)
        self.assertIn("navigator?.clipboard?.writeText", state_script)
        self.assertIn("execCommand", state_script)
        self.assertIn("catalog_health", resource_script)
        self.assertIn("ignore_dir_globs", resource_script)
        self.assertIn("ignore_extensions", resource_script)
        self.assertIn("folder-list", resource_script)
        self.assertIn("resource-breadcrumbs", resource_script)
        self.assertIn("resourceDetails", script)
        self.assertIn("resource_index", resource_script)
        self.assertIn("data-folder-path", script)
        self.assertIn("data-open-resource", script)
        self.assertIn('invoke("open_resource_file"', script)
        self.assertIn('invoke("reveal_resource_file"', script)
        self.assertNotIn("research?.stages", script)
        self.assertNotIn("Research Chapters", script)
        self.assertNotIn("stageOpen", script)
        self.assertNotIn("overview-all-chapters", script)
        self.assertNotIn("<svg", script)
        self.assertIn("advancedOpen", script)
        self.assertIn('state.settingsSection !== "advanced"', script)

    def test_shared_dashboard_visual_styles_remain_after_workbench_retirement(self) -> None:
        html = (asset_root() / "index.html").read_text(encoding="utf-8")
        styles = (asset_root() / "dashboard-components.css").read_text(encoding="utf-8")
        base_styles = (asset_root() / "styles.css").read_text(encoding="utf-8")
        self.assertIn('href="dashboard-components.css"', html)
        for selector in (
            ".lifecycle-steps", ".disclosure",
            ".ws-card", ".ws-list", ".ws-heading", ".ws-body", ".ws-records",
            ".catalog-health-card", ".catalog-health-list", ".cmd-row",
            ".ws-changes-list", ".ws-history-list",
            ".badge.external-label", ".badge.stale-label",
            ".resource-health-bar", ".resource-search-bar", ".resource-ignore-note",
            ".status-strip.hidden", ".metrics.metrics-three",
            ".workspace-lifecycle", ".workspace-lifecycle.idle",
            ".workspace-lifecycle-meta",
        ):
            self.assertIn(selector, styles)
        self.assertIn(".db-rebuild-banner", base_styles)
        self.assertIn(".copy-btn", base_styles)
        self.assertNotIn(".stage-card", styles)
        self.assertNotIn(".stage-list", styles)
        self.assertNotIn(".workbench-browser", styles)
        self.assertNotIn(".workbench-kind-sidebar", styles)

    @unittest.skipUnless(shutil.which("node"), "Node is a development-only optional test runtime")
    def test_workspace_view_renders_changes_history_external_stale_and_open_folder(self):
        state_bytes = (asset_root() / "state.js").read_bytes()
        state_url = "data:text/javascript;base64," + base64.b64encode(state_bytes).decode("ascii")
        ws_path = asset_root() / "workspace-view.js"
        ws_source = ws_path.read_text(encoding="utf-8").replace('"./state.js"', json.dumps(state_url))
        ws_url = "data:text/javascript;base64," + base64.b64encode(ws_source.encode("utf-8")).decode("ascii")
        res_path = asset_root() / "resource-view.js"
        res_source = res_path.read_text(encoding="utf-8").replace('"./state.js"', json.dumps(state_url))
        res_url = "data:text/javascript;base64," + base64.b64encode(res_source.encode("utf-8")).decode("ascii")
        script = f"""
          import assert from 'node:assert/strict';
          import {{createWorkspacePage}} from {json.dumps(ws_url)};
          import {{renderResourceView}} from {json.dumps(res_url)};
          const listeners = new Map();
          const root = {{
            innerHTML: '',
            querySelector: () => ({{ addEventListener: () => {{}} }}),
            querySelectorAll: q => {{
              if (q === '[data-workspace-row]') {{
                return [{{ dataset: {{ workspaceRow: 'wf-stale' }}, addEventListener(t, f) {{ listeners.set(t, f); }} }}];
              }}
              return [];
            }},
          }};
          globalThis.document = {{ activeElement: null }};
          globalThis.window = {{ scrollX: 0, scrollY: 0, scrollTo: () => {{}} }};
          const opened = [];
          const l = (zh, _en) => zh;
          const page = createWorkspacePage({{ container: () => root, onOpenFolder: p => opened.push(p), l, language: () => 'zh-CN' }});
          const monitor = {{
            workflows: [
              {{
                workflow_id: 'wf-stale', track: 'experiment', topic: 'broken-wt',
                branch: 'experiment/broken-wt', status: 'open', current_status: 'blocked',
                path: 'E:/repo/.worktrees/broken', open_path: 'E:/repo/.worktrees/broken',
                managed: true, dirty: true, stale_worktree_dir: true,
                stale_worktree_path: 'E:/repo/.worktrees/broken',
                remediation_command: 'workflow-monitor workflow close wf-stale --cleanup --confirmed',
                changes: [{{ kind: 'M', path: 'app.js' }}, {{ kind: '??', path: 'draft.md' }}],
                history: [{{ time: '2026-12-20 10:00', kind: 'report', result: 'blocked', summary: 'Waiting on review' }}],
                issues: ['directory missing'],
              }},
            ],
            external_worktrees: [
              {{ path: 'E:/repo-ext', branch: 'feat/external-work', dirty: true, changes: [{{ kind: 'M', path: 'README.md' }}] }},
            ],
            conflicts: [], migration_conflicts: [], sync_failures: [],
          }};
          page.show(monitor, null);
          let html = root.innerHTML;
          assert.ok(html.includes('ws-list'));
          assert.ok(html.includes('ws-card'));
          assert.ok(!html.includes('stage-card'));
          assert.ok(!html.includes('stage-list'));
          assert.ok(html.includes('外部工作树'));
          assert.equal((html.match(/<span class="badge[^>]*>外部工作树<\/span>/g) || []).length, 1);
          assert.ok(html.includes('工作树目录已失效'));
          assert.ok(html.includes('feat/external-work'));
          assert.ok(!html.includes('搜索此工作区'));

          // Expand stale row to inspect changes, history, remediation copy button
          listeners.get('click')({{ type: 'click', preventDefault: () => {{}}, repeat: false }});
          html = root.innerHTML;
          assert.ok(html.includes('ws-body'));
          assert.ok(html.includes('app.js'));
          assert.ok(html.includes('draft.md'));
          assert.ok(html.includes('Waiting on review'));
          assert.ok(html.includes('data-copy-text="workflow-monitor workflow close wf-stale --cleanup --confirmed"'));

          // Resource view shows catalog_health summary, priority ordering, and auto-ignore note
          const resState = {{ selectedResourcePath: 'resources/theory', folderOpen: new Set(['resources']), resourcePage: 1, resourceQuery: '', resourceIssuesOnly: false, language: 'zh-CN', records: new Map() }};
          const resHtml = renderResourceView({{
            catalog_health: {{
              all_registered: false, registered_count: 1,
              unregistered_files: ['resources/theory/b.md'],
              unregistered_commands: [{{ path: 'resources/theory/b.md', command: 'wm catalog add resources/theory/b.md' }}],
              missing_files: ['resources/theory/a.md'],
              missing_commands: [{{ path: 'resources/theory/a.md', item_id: 'a1', ack_command: 'wm catalog ack-missing a1', reconcile_command: 'wm catalog reconcile' }}],
            }},
            ignore_dir_globs: ['*_assets', '__pycache__'],
            ignore_extensions: ['.png', '.jpg'],
            resource_index: {{
              folders: [
                {{ path: 'resources', label: '资料', registration: 'preset', exists: true }},
                {{ path: 'resources/theory', label: '理论', registration: 'preset', exists: true }},
              ],
              entries: {{
                'resources/theory': [
                  {{ name: 'z_ok.md', path: 'resources/theory/z_ok.md', entry_type: 'file', registration: 'registered', kind: 'theory', exists: true }},
                  {{ name: 'b.md', path: 'resources/theory/b.md', entry_type: 'file', registration: 'unregistered', kind: 'theory', exists: true }},
                  {{ name: 'a.md', path: 'resources/theory/a.md', entry_type: 'file', registration: 'registered', kind: 'theory', exists: false, status: 'missing' }},
                ],
              }},
            }},
          }}, resState, l);
          assert.ok(resHtml.includes('资料登记需处理'));
          assert.ok(resHtml.includes('*_assets'));
          assert.ok(resHtml.includes('.png'));
          const tbodyHtml = resHtml.slice(resHtml.indexOf('<tbody>'));
          assert.ok(tbodyHtml.indexOf('a.md') < tbodyHtml.indexOf('b.md'));
          assert.ok(tbodyHtml.indexOf('b.md') < tbodyHtml.indexOf('z_ok.md'));
          assert.ok(resHtml.includes('data-copy-text="wm catalog add resources/theory/b.md"'));
          assert.ok(resHtml.includes('data-copy-text="wm catalog ack-missing a1"'));
        """
        subprocess.run(["node", "--input-type=module", "-"], input=script, text=True, encoding="utf-8", check=True)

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

    def test_build_notes_bridge(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        bridge = WebDashboardBridge(FakeProvider(root))
        self.assertNotIn("research_understanding_guide_available", bridge.ready()["data"])
        self.assertNotIn("physics_roadmap_available", bridge.ready()["data"])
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
