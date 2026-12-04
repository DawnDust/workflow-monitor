from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
