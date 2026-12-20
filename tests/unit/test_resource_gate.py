import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from project_hooks.core.catalog import is_missing_acknowledged
from project_hooks.core.resource_gate import task_resource_gate
from project_hooks.infrastructure.system.task_resources import inspect_task_resources
from project_hooks.infrastructure.system.resource_layout import (
    RESOURCE_DIRECTORIES,
    catalog_consistency_issues,
    catalog_health_summary,
)
from project_hooks.ui.cli.catalog_commands import CatalogError, catalog_command, reconcile_items
from project_hooks.ui.cli.parser import build_parser


class ResourceGateTests(unittest.TestCase):
    def test_archived_catalog_reference_keeps_history_without_requiring_path(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            path = "resources/source/input.pdf"
            item = {"item_id": "input", "kind": "literature", "path": path, "status": "archived", "metadata": {}}
            with patch("project_hooks.infrastructure.system.task_resources.catalog_consistency_issues", return_value=[]):
                gate = inspect_task_resources(root, {"declaration": {"deliverable": ["catalog:input"]}},
                                              [], [item], [], [])
            self.assertEqual(gate["blockers"], [])

    def test_active_catalog_reference_still_requires_a_file(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            path = "resources/source/input.pdf"
            item = {"item_id": "input", "kind": "literature", "path": path, "status": "active", "metadata": {}}
            with patch("project_hooks.infrastructure.system.task_resources.catalog_consistency_issues", return_value=[]):
                gate = inspect_task_resources(root, {"declaration": {"deliverable": ["catalog:input"]}},
                                              [], [item], [], [])
            self.assertEqual(gate["blockers"][0]["code"], "TASK_RESOURCE_MISSING")

    def test_reconcile_checks_the_metadata_hash_that_will_be_recorded(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "resources/source").mkdir(parents=True)
            (root / "resources/source/moved.pdf").write_bytes(b"original")
            original_hash = hashlib.sha256(b"original").hexdigest()
            item = {"item_id": "input", "kind": "literature", "path": "resources/source/input.pdf",
                    "title": "Input", "summary": "", "tags_json": "[]", "source": "",
                    "created_at": "2026-09-30", "status": "active",
                    "metadata_json": json.dumps({"sha256": original_hash})}
            database = Mock()
            database.catalog_items.return_value = [item]
            runtime = SimpleNamespace(root=root, database=lambda: database,
                                      write_context=lambda: ({"task_id": "review"}, "sandbox/test"),
                                      persist=Mock(), emit=Mock())
            plan = {"items": [{"item_id": "input", "old_path": item["path"],
                               "new_path": "resources/source/moved.pdf", "action": "repair",
                               "reason": "unique_hash", "expected_hash": original_hash}], "reserved_paths": []}
            with patch("project_hooks.ui.cli.catalog_commands.reconcile_plan", return_value=plan), \
                    patch("project_hooks.ui.cli.catalog_commands.file_metadata", return_value={"sha256": "changed-hash"}):
                with self.assertRaisesRegex(CatalogError, "候选内容在核对期间变化"):
                    reconcile_items(SimpleNamespace(apply=True), runtime)
            runtime.persist.assert_not_called()
            runtime.emit.assert_not_called()

    def test_external_resource_root_is_a_hard_health_failure(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "project"
            root.mkdir()
            with patch.object(Path, "resolve", autospec=True,
                              side_effect=lambda path: Path(name) / "external" if path.name == "resources" else path):
                issues = catalog_consistency_issues(root, [], [])
            self.assertEqual(issues[0]["code"], "RESOURCE_ROOT_ESCAPE")
            self.assertTrue(issues[0]["hard"])

    def _make_required_dirs(self, root: Path) -> None:
        for entry in RESOURCE_DIRECTORIES:
            if entry.required:
                (root / entry.relative_path).mkdir(parents=True, exist_ok=True)

    def test_missing_acknowledged_suppresses_warnings_and_blockers(self):
        self.assertFalse(is_missing_acknowledged({"metadata": {}}))
        self.assertTrue(is_missing_acknowledged({"metadata": {"missing_acknowledged": True}}))

        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self._make_required_dirs(root)
            item = {
                "item_id": "legacy-missing",
                "kind": "literature",
                "path": "resources/source/removed.pdf",
                "status": "active",
                "metadata": {"missing_acknowledged": True, "missing_ack_reason": "moved offline"},
            }
            summary = catalog_health_summary(root, [item], [])
            self.assertEqual(summary["hard_issues"], [])
            self.assertEqual(summary["missing_files"], [])
            self.assertEqual(summary["acknowledged_missing_count"], 1)
            self.assertTrue(summary["all_registered"])

            gate = inspect_task_resources(
                root,
                {"declaration": {"deliverable": ["catalog:legacy-missing"]}},
                [],
                [item],
                [],
                [item["path"]],
            )
            self.assertEqual(gate["blockers"], [])
            self.assertEqual(gate["pending"], [])

    def test_acknowledge_missing_cli_sets_and_clears_metadata(self):
        parser = build_parser()
        set_args = parser.parse_args(["catalog", "acknowledge-missing", "lit-1", "--reason", "offline archive"])
        self.assertEqual(set_args.catalog_command, "acknowledge-missing")
        self.assertEqual(set_args.item_id, "lit-1")
        self.assertEqual(set_args.reason, "offline archive")
        self.assertFalse(set_args.clear)

        clear_args = parser.parse_args(["catalog", "acknowledge-missing", "lit-1", "--clear"])
        self.assertTrue(clear_args.clear)

        row = {
            "item_id": "lit-1",
            "kind": "literature",
            "title": "Paper",
            "summary": "",
            "path": "resources/source/paper.pdf",
            "status": "active",
            "tags_json": "[]",
            "source": "",
            "metadata_json": "{}",
            "created_at": "2026-12-20",
        }
        database = Mock()
        database.catalog_item.return_value = dict(row)
        emitted = []
        runtime = SimpleNamespace(
            root=Path("."),
            database=lambda: database,
            write_context=lambda: ({"task_id": "t1"}, "main"),
            emit=lambda event_type, branch, task_id, payload: (
                emitted.append((event_type, payload)) or {"event_type": event_type, "payload": payload}
            ),
            persist=Mock(),
        )
        result = catalog_command(set_args, runtime)
        self.assertTrue(result["metadata"]["missing_acknowledged"])
        self.assertEqual(result["metadata"]["missing_ack_reason"], "offline archive")
        self.assertEqual(emitted[-1][0], "catalog.item_upserted")

        updated_row = dict(row, metadata_json=json.dumps(result["metadata"]))
        database.catalog_item.return_value = updated_row
        cleared = catalog_command(clear_args, runtime)
        self.assertNotIn("missing_acknowledged", cleared["metadata"])
        self.assertNotIn("missing_ack_reason", cleared["metadata"])

    def test_preexisting_missing_item_stays_non_blocking_warning(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self._make_required_dirs(root)
            old_item = {
                "item_id": "old-missing",
                "kind": "theory",
                "path": "resources/theory/old.md",
                "status": "active",
                "metadata": {},
            }
            sibling = root / "resources/theory/note.md"
            sibling.write_text("note", encoding="utf-8")
            sibling_item = {
                "item_id": "sibling",
                "kind": "theory",
                "path": "resources/theory/note.md",
                "status": "active",
                "metadata": {},
            }
            baseline = catalog_consistency_issues(root, [old_item, sibling_item], [])
            # Even when the task touches a sibling in the same folder or references the path,
            # pre-existing missing files remain pending warnings rather than blockers.
            gate = inspect_task_resources(
                root,
                {"declaration": {}, "resource_baseline": baseline},
                [],
                [old_item, sibling_item],
                [],
                ["resources/theory/note.md", "resources/theory/old.md"],
            )
            self.assertEqual(gate["blockers"], [])
            self.assertEqual([i["code"] for i in gate["pending"]], ["RESOURCE_MISSING"])
            self.assertEqual(gate["pending"][0]["item_id"], "old-missing")

    def test_task_scoped_new_unindexed_and_deleted_doc_block_while_assets_ignored(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self._make_required_dirs(root)
            existing = root / "resources/theory/existing.md"
            existing.write_text("doc", encoding="utf-8")
            existing_item = {
                "item_id": "existing",
                "kind": "theory",
                "path": "resources/theory/existing.md",
                "status": "active",
                "metadata": {},
            }
            baseline = catalog_consistency_issues(root, [existing_item], [])
            self.assertEqual(baseline, [])

            # Task deletes an existing active document, adds a new unindexed doc, and writes ignored assets.
            existing.unlink()
            (root / "resources/theory/new_doc.md").write_text("new", encoding="utf-8")
            (root / "resources/theory/fig_assets").mkdir()
            (root / "resources/theory/fig_assets/plot.png").write_bytes(b"png")
            (root / "resources/theory/diagram.svg").write_text("<svg/>", encoding="utf-8")

            summary = catalog_health_summary(root, [existing_item], [])
            self.assertEqual(summary["hard_issues"], [])
            self.assertEqual(summary["unregistered_files"], ["resources/theory/new_doc.md"])
            self.assertEqual(summary["missing_files"], ["resources/theory/existing.md"])
            self.assertFalse(summary["all_registered"])

            gate = inspect_task_resources(
                root,
                {"declaration": {}, "resource_baseline": baseline},
                [],
                [existing_item],
                [],
                ["resources/theory/existing.md", "resources/theory/new_doc.md"],
            )
            blocker_pairs = sorted((b["code"], b["path"]) for b in gate["blockers"])
            self.assertEqual(
                blocker_pairs,
                [
                    ("RESOURCE_MISSING", "resources/theory/existing.md"),
                    ("RESOURCE_UNINDEXED", "resources/theory/new_doc.md"),
                    ("TASK_RESOURCE_MISSING", "resources/theory/existing.md"),
                ],
            )
            self.assertEqual(gate["pending"], [])
