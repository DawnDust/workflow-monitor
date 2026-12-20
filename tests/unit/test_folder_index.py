import json
import os
import tempfile
import unittest
from pathlib import Path

from project_hooks.infrastructure.system.folder_index import folder_index, render_folder_index
from project_hooks.infrastructure.system.resource_layout import (
    DEFAULT_IGNORE_DIR_GLOBS,
    DEFAULT_IGNORE_EXTENSIONS,
    catalog_consistency_issues,
    catalog_ignore_rules,
    is_ignored_resource_path,
    resource_directory_snapshot,
)
from project_hooks.infrastructure.system.resource_reconciliation import reconcile_plan


class FolderIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project"
        (self.root / "program/outputs").mkdir(parents=True)
        (self.root / "resources/theory/notes").mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_direct_contents_empty_folders_and_missing_registration(self):
        (self.root / "program/outputs/result.csv").write_text("1,2")
        (self.root / "resources/analysis").mkdir()
        (self.root / "resources/analysis/legacy.py").write_text("print('ignored')")
        (self.root / "resources/theory/notes/proof.md").write_text("proof")
        folders = [{"folder_id": "missing", "path": "resources/theory/empty", "name": "空目录", "purpose": "待加工", "status": "active"}]
        items = [{"item_id": "gone", "kind": "theory", "path": "resources/theory/vanished/a.md", "title": "Lost", "status": "active", "metadata": {}}]
        result = folder_index(self.root, items, folders)
        self.assertNotIn("program", result["entries"])
        self.assertFalse(any(path.startswith("resources/analysis") for path in result["entries"]))
        self.assertFalse(any(folder["path"].startswith("resources/analysis") for folder in result["folders"]))
        self.assertIn("resources/theory/notes", result["entries"])
        self.assertEqual(result["entries"]["resources/theory/notes"][0]["name"], "proof.md")
        self.assertFalse(result["entries"]["resources/theory/vanished"][0]["exists"])
        indexed = {f["path"]: f for f in result["folders"]}
        self.assertEqual(indexed[folders[0]["path"]]["status"], "missing")
        self.assertNotIn("program/outputs", indexed)
        self.assertNotIn("resources/outputs", indexed)
        self.assertIn("resources/tutorials", indexed)
        self.assertIn("resources/translations", indexed)
        self.assertIn("resources/plans", indexed)
        self.assertIn("待加工", render_folder_index(result))

    def test_empty_actual_folder_and_legacy_outputs_still_visible(self):
        (self.root / "resources/outputs").mkdir()
        (self.root / "resources/theory/empty").mkdir(parents=True)
        result = folder_index(self.root, [], [])
        self.assertEqual(result["entries"]["resources/theory/empty"], [])
        self.assertIn("resources/outputs", {f["path"] for f in result["folders"]})

    def test_program_and_legacy_analysis_files_are_not_indexed(self):
        path = self.root / "program/main.py"
        path.write_text("print('program')")
        legacy = self.root / "resources/analysis/legacy.py"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("print('legacy')")
        item = {"item_id": "legacy", "path": "resources/analysis/legacy.py", "kind": "simulation",
                "title": "legacy", "status": "active", "metadata": {}}
        result = folder_index(self.root, [item], [])
        self.assertFalse(any(path.startswith("program") for path in result["entries"]))
        self.assertFalse(any("main.py" in str(entry) for values in result["entries"].values() for entry in values))
        self.assertFalse(any(path.startswith("resources/analysis") for path in result["entries"]))

    def test_legacy_bundle_is_not_indexed(self):
        path = self.root / "resources/analysis/program/outputs/result.csv"
        path.parent.mkdir(parents=True)
        path.write_text("result")
        item = {"item_id": "bundle", "path": "resources/analysis/program", "kind": "simulation", "title": "计算包", "status": "active", "metadata": {"entry_type": "bundle"}}
        result = folder_index(self.root, [item], [])
        self.assertFalse(any(folder["path"].startswith("resources/analysis") for folder in result["folders"]))
        self.assertFalse(any(path.startswith("resources/analysis") for path in result["entries"]))

    def test_external_links_are_not_scanned(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret")
        linked = self.root / "resources/analysis/linked"
        try:
            os.symlink(outside, linked, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        result = folder_index(self.root, [], [])
        self.assertFalse(any("secret" in str(entry) for entries in result["entries"].values() for entry in entries))
        self.assertNotIn("resources/analysis/linked", {f["path"] for f in result["folders"]})

    def test_external_resource_root_is_rejected(self):
        other = Path(self.temp.name) / "other"
        other.mkdir()
        linked_root = Path(self.temp.name) / "linked-project"
        linked_root.mkdir()
        try:
            os.symlink(other, linked_root / "resources", target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        result = folder_index(linked_root, [], [])
        self.assertEqual(result["entries"], {})
        self.assertIn("error", result)

    def test_asset_dirs_and_image_extensions_are_auto_ignored(self):
        self.assertEqual(catalog_ignore_rules(), (DEFAULT_IGNORE_DIR_GLOBS, DEFAULT_IGNORE_EXTENSIONS))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/fig_assets/plot.csv"))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/fig_assets/"))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/assets/readme.txt"))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/diagram.PNG"))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/chart.svg"))
        self.assertFalse(is_ignored_resource_path("resources/theory/notes/my_assets_note.md"))
        self.assertFalse(is_ignored_resource_path("resources/theory/notes/paper.md"))

        notes = self.root / "resources/theory/notes"
        (notes / "paper.md").write_text("paper", encoding="utf-8")
        (notes / "diagram.png").write_bytes(b"png")
        (notes / "chart.SVG").write_text("<svg/>", encoding="utf-8")
        (notes / "fig_assets").mkdir()
        (notes / "fig_assets/data.csv").write_text("1,2", encoding="utf-8")
        (notes / "assets").mkdir()
        (notes / "assets/helper.md").write_text("asset", encoding="utf-8")

        result = folder_index(self.root, [], [])
        folder_paths = {f["path"] for f in result["folders"]}
        self.assertNotIn("resources/theory/notes/fig_assets", folder_paths)
        self.assertNotIn("resources/theory/notes/assets", folder_paths)
        note_names = {entry["name"] for entry in result["entries"]["resources/theory/notes"]}
        self.assertEqual(note_names, {"paper.md"})

        snapshot = {d["path"]: d for d in resource_directory_snapshot(self.root, [], [])}
        self.assertNotIn("resources/theory/notes/fig_assets", snapshot)
        self.assertEqual(snapshot["resources/theory/notes"]["unindexed_files"], ["resources/theory/notes/paper.md"])

        issues = catalog_consistency_issues(self.root, [], [])
        unindexed = [i["path"] for i in issues if i["code"] == "RESOURCE_UNINDEXED"]
        self.assertEqual(unindexed, ["resources/theory/notes/paper.md"])

    def test_custom_catalog_ignore_config_override(self):
        notes = self.root / "resources/theory/notes"
        (notes / "fig_assets").mkdir()
        (notes / "fig_assets/data.csv").write_text("1,2", encoding="utf-8")
        (notes / "diagram.png").write_bytes(b"png")
        (notes / "scratch_tmp").mkdir()
        (notes / "scratch_tmp/draft.md").write_text("tmp", encoding="utf-8")
        (notes / "old.bak").write_text("bak", encoding="utf-8")

        custom_cfg = {"catalog": {"ignore_dir_globs": ["scratch_*"], "ignore_extensions": [".bak"]}}
        self.assertEqual(catalog_ignore_rules(custom_cfg), (("scratch_*",), (".bak",)))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/scratch_tmp/draft.md", custom_cfg))
        self.assertTrue(is_ignored_resource_path("resources/theory/notes/old.bak", custom_cfg))
        self.assertFalse(is_ignored_resource_path("resources/theory/notes/diagram.png", custom_cfg))
        self.assertFalse(is_ignored_resource_path("resources/theory/notes/fig_assets/data.csv", custom_cfg))

        # Write workflow.json and verify automatic loading when config=None.
        cfg_path = self.root / ".workflow-monitor/workflow.json"
        cfg_path.parent.mkdir(parents=True)
        cfg_path.write_text(json.dumps(custom_cfg), encoding="utf-8")

        issues = catalog_consistency_issues(self.root, [], [])
        unindexed = sorted(i["path"] for i in issues if i["code"] == "RESOURCE_UNINDEXED")
        self.assertEqual(
            unindexed,
            ["resources/theory/notes/diagram.png", "resources/theory/notes/fig_assets/data.csv"],
        )
        index = folder_index(self.root, [], [])
        folder_paths = {f["path"] for f in index["folders"]}
        self.assertIn("resources/theory/notes/fig_assets", folder_paths)
        self.assertNotIn("resources/theory/notes/scratch_tmp", folder_paths)

    def test_reconcile_plan_skips_ignored_assets_and_acknowledged_missing(self):
        notes = self.root / "resources/theory/notes"
        (notes / "fig_assets").mkdir()
        (notes / "fig_assets/doc.md").write_text("same", encoding="utf-8")
        (notes / "doc.png").write_bytes(b"png")
        items = [
            {
                "item_id": "ack-missing",
                "kind": "theory",
                "path": "resources/theory/notes/gone.md",
                "status": "active",
                "metadata": {"missing_acknowledged": True, "missing_ack_reason": "external archive"},
            },
            {
                "item_id": "active-missing",
                "kind": "theory",
                "path": "resources/theory/notes/doc.md",
                "status": "active",
                "metadata": {},
            },
        ]
        plan = reconcile_plan(self.root, items)
        self.assertEqual([entry["item_id"] for entry in plan["items"]], ["active-missing"])
        self.assertEqual(plan["items"][0]["candidates"], [])
