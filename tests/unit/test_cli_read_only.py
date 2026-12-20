from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from project_hooks.ui.cli import commands as cli_commands
from project_hooks.ui.cli.catalog_commands import scan_items
from project_hooks.ui.cli.parser import build_parser


class CliReadOnlyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = build_parser()

    def test_command_is_read_only_and_lock_matrix(self) -> None:
        read_only_cases = [
            ["catalog", "list"],
            ["catalog", "show", "item-1"],
            ["catalog", "context"],
            ["catalog", "folder", "list"],
            ["catalog", "folder", "index"],
            ["catalog", "reconcile"],
            ["catalog", "scan", "--dry-run"],
            ["catalog", "scan", "--root", "resources/reports", "--kind", "report", "--dry-run"],
            ["catalog", "ingest", "resources/source/paper.pdf", "--dry-run"],
            ["catalog", "bulk-update", "--all", "--add-tag", "reviewed", "--dry-run"],
            ["privacy", "sanitize-events"],
            ["privacy", "sanitize-events", "--base-ref", "main"],
            ["update", "--check", "--from-exe", "workflow-monitor.exe"],
            ["end", "--check-only"],
            ["worktree", "enable", "--check"],
            ["worktree", "migrate", "--check"],
            ["worktree", "remove", "20261204-001"],
            ["workflow", "close", "wf-1"],
        ]
        write_lock_cases = [
            ["catalog", "scan"],
            ["catalog", "ingest", "resources/source/paper.pdf"],
            ["catalog", "bulk-update", "--all", "--add-tag", "reviewed"],
            ["catalog", "reconcile", "--apply"],
            ["catalog", "add", "--kind", "theory", "--title", "Note"],
            ["privacy", "sanitize-events", "--apply"],
        ]
        with patch.object(cli_commands, "registry_for", return_value=None):
            for argv in read_only_cases:
                with self.subTest(read_only=argv):
                    args = self.parser.parse_args(argv)
                    self.assertTrue(cli_commands.command_is_read_only(args))
                    self.assertFalse(cli_commands.command_requires_project_lock(args))
            for argv in write_lock_cases:
                with self.subTest(write=argv):
                    args = self.parser.parse_args(argv)
                    self.assertFalse(cli_commands.command_is_read_only(args))
                    self.assertTrue(cli_commands.command_requires_project_lock(args))

    def test_scan_items_dry_run_is_side_effect_free_across_all_change_types(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "resources/reports").mkdir(parents=True)
            (root / "resources/data").mkdir(parents=True)
            (root / "resources/source").mkdir(parents=True)
            (root / "resources/theory").mkdir(parents=True)
            (root / "resources/others/sim-changed").mkdir(parents=True)

            # 1. Unregistered non-ignored file -> add
            (root / "resources/reports/summary.md").write_text("# Summary\n", encoding="utf-8")
            # 2. Modified registered file -> update
            modified = root / "resources/data/sample.csv"
            modified.write_text("x\n2\n", encoding="utf-8")
            # 3. Moved registered file (same content hash) -> reconcile
            moved_bytes = b"%PDF-moved"
            moved_hash = hashlib.sha256(moved_bytes).hexdigest()
            (root / "resources/source/renamed.pdf").write_bytes(moved_bytes)
            # 4. Changed simulation bundle -> update
            (root / "resources/others/sim-changed/run.py").write_text("print(2)\n", encoding="utf-8")

            rows = [
                {
                    "item_id": "data-1",
                    "kind": "data",
                    "title": "sample",
                    "summary": "",
                    "path": "resources/data/sample.csv",
                    "status": "active",
                    "tags_json": "[]",
                    "source": "",
                    "created_at": "2026-12-03 00:00:00",
                    "metadata_json": json.dumps({"sha256": "outdated", "file_size": 1}),
                },
                {
                    "item_id": "lit-moved",
                    "kind": "literature",
                    "title": "old",
                    "summary": "",
                    "path": "resources/source/old.pdf",
                    "status": "active",
                    "tags_json": "[]",
                    "source": "",
                    "created_at": "2026-12-03 00:00:00",
                    "metadata_json": json.dumps({"sha256": moved_hash, "file_size": len(moved_bytes)}),
                },
                {
                    "item_id": "theory-gone",
                    "kind": "theory",
                    "title": "gone",
                    "summary": "",
                    "path": "resources/theory/gone.md",
                    "status": "active",
                    "tags_json": "[]",
                    "source": "",
                    "created_at": "2026-12-03 00:00:00",
                    "metadata_json": json.dumps({"sha256": "deadbeef", "file_size": 10}),
                },
                {
                    "item_id": "sim-changed",
                    "kind": "simulation",
                    "title": "sim changed",
                    "summary": "",
                    "path": "resources/others/sim-changed",
                    "status": "active",
                    "tags_json": "[]",
                    "source": "",
                    "created_at": "2026-12-03 00:00:00",
                    "metadata_json": json.dumps({"entry_type": "bundle", "tree_sha256": "old-tree", "file_count": 1, "total_bytes": 1}),
                },
                {
                    "item_id": "sim-missing",
                    "kind": "simulation",
                    "title": "sim missing",
                    "summary": "",
                    "path": "resources/others/sim-missing",
                    "status": "active",
                    "tags_json": "[]",
                    "source": "",
                    "created_at": "2026-12-03 00:00:00",
                    "metadata_json": json.dumps({"entry_type": "bundle", "tree_sha256": "missing-tree", "file_count": 1, "total_bytes": 1}),
                },
            ]

            def make_db() -> Mock:
                db = Mock()
                db.catalog_items.return_value = [dict(row) for row in rows]
                db.catalog_folders.return_value = []
                return db

            write_context = Mock(side_effect=AssertionError("write_context must not be called in dry-run"))
            emit = Mock(side_effect=AssertionError("emit must not be called in dry-run"))
            persist = Mock(side_effect=AssertionError("persist must not be called in dry-run"))
            runtime = SimpleNamespace(
                root=root,
                database=make_db,
                emit=emit,
                persist=persist,
                write_context=write_context,
                timestamp=lambda: "2026-12-04 00:00:00（Asia/Shanghai）",
            )

            result = scan_items(SimpleNamespace(root=None, kind=None, dry_run=True), runtime)
            self.assertTrue(result["dry_run"])
            write_context.assert_not_called()
            emit.assert_not_called()
            persist.assert_not_called()

            by_path = {(change["action"], change["path"]): change["item_id"] for change in result["changes"]}
            self.assertIn(("add", "resources/reports/summary.md"), by_path)
            self.assertEqual(by_path[("update", "resources/data/sample.csv")], "data-1")
            self.assertEqual(by_path[("reconcile", "resources/source/renamed.pdf")], "lit-moved")
            self.assertEqual(by_path[("missing", "resources/theory/gone.md")], "theory-gone")
            self.assertEqual(by_path[("update", "resources/others/sim-changed")], "sim-changed")
            self.assertEqual(by_path[("missing", "resources/others/sim-missing")], "sim-missing")

    def test_scan_items_write_mode_still_requires_write_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = SimpleNamespace(
                root=Path(directory),
                write_context=Mock(side_effect=RuntimeError("没有活动任务")),
            )
            with self.assertRaisesRegex(RuntimeError, "没有活动任务"):
                scan_items(SimpleNamespace(root=None, kind=None, dry_run=False), runtime)
            runtime.write_context.assert_called_once()


if __name__ == "__main__":
    unittest.main()
