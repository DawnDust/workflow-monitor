from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from project_hooks.infrastructure.system import workflow_views
from project_hooks.infrastructure.system.workflow_views import _is_disposable_ignored
from project_hooks.ui.cli.commands import command_is_read_only
from project_hooks.ui.cli.parser import build_parser


class WorktreeCleanupClassifierTests(unittest.TestCase):
    def test_disposable_runtime_and_test_caches_are_classified_disposable(self):
        disposable = (
            "__pycache__/module.cpython-312.pyc",
            "project_hooks/__pycache__/cli.cpython-312.pyc",
            "pkg/sub/__pycache__/helper.pyc",
            "foo.pyc",
            "nested/bar.pyo",
            ".pytest_cache/v/cache/nodeids",
            "sub/.pytest_cache/README.md",
            ".mypy_cache/3.12/mod.data.json",
            ".ruff_cache/0.5.0/entries",
            ".coverage",
            ".coverage.WIN-HOST.1234.5678",
            "sub/.coverage.1",
            "workflow-monitor.exe",
            "Workflow-Monitor.EXE",
            "./workflow-monitor.exe",
            r"project_hooks\__pycache__\win.pyc",
        )
        for path in disposable:
            with self.subTest(path=path):
                self.assertTrue(_is_disposable_ignored(path))

    def test_protected_ignored_outputs_and_build_roots_stay_protected(self):
        protected = (
            "",
            ".",
            "build/experiment-result.txt",
            "build/lib/__pycache__/x.pyc",
            "dist/workflow-monitor.exe",
            "dist/release.zip",
            ".venv/Lib/site-packages/pkg.py",
            ".venv/Lib/site-packages/__pycache__/pkg.pyc",
            "diagnostics-export/report.zip",
            "outputs/sim_result.csv",
            "data/run_01.npy",
            "notes/.coverage_summary.md",
            "coverage.xml",
            "htmlcov/index.html",
            "native/ext.pyd",
            "nested/workflow-monitor.exe",
            "my_dir/.pytest_cache_backup/file.txt",
        )
        for path in protected:
            with self.subTest(path=path):
                self.assertFalse(_is_disposable_ignored(path))

    def test_archive_validated_cleanup_preview_is_read_only_until_confirmed(self):
        parser = build_parser()
        plain = parser.parse_args(["exploration", "archive-validated", "experiment/demo"])
        preview = parser.parse_args(["exploration", "archive-validated", "experiment/demo", "--cleanup"])
        confirmed = parser.parse_args(["exploration", "archive-validated", "experiment/demo", "--cleanup", "--confirmed"])
        self.assertFalse(command_is_read_only(plain))
        self.assertTrue(command_is_read_only(preview))
        self.assertFalse(command_is_read_only(confirmed))

    def test_workflow_close_force_flag_and_read_only_preview(self):
        parser = build_parser()
        preview = parser.parse_args(["workflow", "close", "wf-1", "--cleanup"])
        forced = parser.parse_args(["workflow", "close", "wf-1", "--cleanup", "--confirmed", "--force"])
        self.assertFalse(preview.force)
        self.assertTrue(command_is_read_only(preview))
        self.assertTrue(forced.force)
        self.assertFalse(command_is_read_only(forced))

    def test_project_snapshot_surfaces_external_worktrees_and_stale_archived_dirs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / ".git").mkdir()
            stale_dir = root / ".worktrees" / "20261201-001-old"
            stale_dir.mkdir(parents=True)
            ext_dir = root / ".worktrees" / "external-wt"
            ext_dir.mkdir(parents=True)

            class _FakeRegistry:
                def setting(self, key):
                    return key == "unified"

                def workflows(self):
                    return [
                        {"workflow_id": "main", "branch": "main", "track": "stable", "path": str(root), "status": "open"},
                        {
                            "workflow_id": "20261201-001",
                            "branch": "experiment/old",
                            "archive_branch": "archive/experiment/old",
                            "track": "experiment",
                            "path": str(stale_dir),
                            "status": "archived",
                        },
                    ]

            fake_trees = [
                {"path": str(root), "branch": "main"},
                {"path": str(stale_dir), "branch": "archive/experiment/old"},
                {"path": str(ext_dir), "branch": "feat/manual-ext"},
            ]
            with mock.patch.object(workflow_views, "registry_for", return_value=_FakeRegistry()), \
                    mock.patch.object(workflow_views.service, "snapshot", return_value={"tasks": [], "worktrees": fake_trees, "pending_events": 0}):
                snap = workflow_views.project_snapshot(root, known_primary=True)

            by_id = {w["workflow_id"]: w for w in snap["workflows"]}
            self.assertTrue(by_id["main"]["managed"])
            self.assertTrue(by_id["20261201-001"]["stale_worktree_dir"])
            self.assertEqual(
                by_id["20261201-001"]["remediation_command"],
                "workflow close 20261201-001 --cleanup --confirmed",
            )
            ext = next(w for w in snap["workflows"] if w["status"] == "external")
            self.assertFalse(ext["managed"])
            self.assertEqual(ext["branch"], "feat/manual-ext")
            self.assertEqual(ext["path"], str(ext_dir))
            self.assertEqual(len(snap["external_worktrees"]), 1)
            self.assertEqual(snap["external_worktrees"][0]["status"], "external")


if __name__ == "__main__":
    unittest.main()
