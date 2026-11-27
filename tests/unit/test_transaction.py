from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks.infrastructure.persistence.atomic_io import (
    atomic_replace,
    publish_exclusive_file,
    safe_unlink,
)
from project_hooks.infrastructure.persistence.transaction import _publish_lock, mutation_lock
from project_hooks.infrastructure.system.resource_layout import files_under
from project_hooks.infrastructure.system.resource_reconciliation import reconcile_plan
from project_hooks.infrastructure.system.verification import software_input_files
from project_hooks.ui.cli import commands as cli_commands


class MutationLockTests(unittest.TestCase):
    def test_another_process_reports_the_active_writer_as_busy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            script = """
import json, sys
from pathlib import Path
from project_hooks.infrastructure.persistence.transaction import MutationLockError, mutation_lock
try:
    with mutation_lock(Path(sys.argv[1]), command='catalog.ingest', timeout=0):
        pass
except MutationLockError as exc:
    print(json.dumps({'lock_owner': exc.lock_owner, 'retry_after_seconds': exc.retry_after_seconds}))
"""
            with mutation_lock(state_dir, command="update", timeout=1):
                result = subprocess.run(
                    [sys.executable, "-c", script, str(state_dir)],
                    cwd=Path(__file__).resolve().parents[2],
                    text=True, encoding="utf-8", capture_output=True, check=True,
                )

            receipt = json.loads(result.stdout)
            self.assertEqual(receipt["lock_owner"]["command"], "update")
            self.assertEqual(receipt["lock_owner"]["pid"], __import__("os").getpid())
            self.assertEqual(receipt["retry_after_seconds"], 1)

    def test_atomic_replace_retries_transient_windows_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / "temp.jsonl"
            dst = root / "events.jsonl"
            src.write_text("new\n", encoding="utf-8")
            dst.write_text("old\n", encoding="utf-8")
            real_replace = os.replace
            calls = 0

            def flaky_replace(left, right):
                nonlocal calls
                calls += 1
                if calls <= 2:
                    raise PermissionError(13, "Access denied", str(left), 5, str(right))
                return real_replace(left, right)

            with (
                patch("project_hooks.infrastructure.persistence.atomic_io.os.name", "nt"),
                patch("project_hooks.infrastructure.persistence.atomic_io.os.replace", side_effect=flaky_replace),
                patch("project_hooks.infrastructure.persistence.atomic_io.time.sleep") as slept,
            ):
                atomic_replace(src, dst, delays=(0.01, 0.01, 0.01))

            self.assertEqual(calls, 3)
            self.assertEqual(slept.call_count, 2)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new\n")
            self.assertFalse(src.exists())

    def test_atomic_replace_does_not_retry_non_transient_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch("project_hooks.infrastructure.persistence.atomic_io.os.name", "nt"),
                patch("project_hooks.infrastructure.persistence.atomic_io.time.sleep") as slept,
            ):
                with self.assertRaises(FileNotFoundError):
                    atomic_replace(root / "missing.tmp", root / "dst.json", delays=(0.01, 0.01))
            slept.assert_not_called()

    def test_publish_exclusive_file_retries_and_falls_back_on_winerror_and_safe_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / "tmp.lock"
            dst = root / "mutation.lock"
            src.write_bytes(b'{"token":"a"}\n')
            real_link = os.link
            attempts = 0

            def flaky_link(left, right):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise PermissionError(13, "Access denied", str(left), 5, str(right))
                return real_link(left, right)

            with (
                patch("project_hooks.infrastructure.persistence.atomic_io.os.name", "nt"),
                patch("project_hooks.infrastructure.persistence.atomic_io.os.link", side_effect=flaky_link),
                patch("project_hooks.infrastructure.persistence.atomic_io.time.sleep"),
            ):
                self.assertTrue(publish_exclusive_file(src, dst, fallback_bytes=b'{"token":"a"}\n', delays=(0.01, 0.01)))
                self.assertFalse(publish_exclusive_file(src, dst, fallback_bytes=b'{"token":"b"}\n', delays=(0.01,)))

            dst.unlink()
            winerror1 = OSError("Invalid function")
            winerror1.winerror = 1
            with (
                patch("project_hooks.infrastructure.persistence.atomic_io.os.name", "nt"),
                patch("project_hooks.infrastructure.persistence.atomic_io.os.link", side_effect=winerror1),
                patch("project_hooks.infrastructure.persistence.atomic_io.time.sleep"),
            ):
                self.assertTrue(publish_exclusive_file(src, dst, fallback_bytes=b'{"token":"fallback"}\n', delays=(0.01,)))
            self.assertEqual(dst.read_bytes(), b'{"token":"fallback"}\n')

            # Cleanup PermissionError during temp unlink must not orphan or abort _publish_lock.
            lock_dst = root / "state" / "mutation.lock"
            lock_dst.parent.mkdir()
            with patch("project_hooks.infrastructure.persistence.atomic_io.os.unlink", side_effect=PermissionError("locked")):
                with patch("project_hooks.infrastructure.persistence.atomic_io.os.name", "nt"):
                    with patch("project_hooks.infrastructure.persistence.atomic_io.time.sleep"):
                        self.assertTrue(_publish_lock(lock_dst, {"token": "ok"}))
            safe_unlink(lock_dst, ignore_errors=False)

    def test_snapshot_respects_gitignore_on_unborn_repo_and_handles_cjk_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            (root / ".gitignore").write_text("ignored_venv/\n*.bin\n", encoding="utf-8")
            (root / "ignored_venv").mkdir()
            (root / "ignored_venv" / "huge.py").write_text("ignored\n", encoding="utf-8")
            (root / "dump.bin").write_bytes(b"abc")
            (root / "resources" / "theory").mkdir(parents=True)
            tracked = root / "resources" / "theory" / "笔记.md"
            tracked.write_text("v1\n", encoding="utf-8")

            old_root = cli_commands.ROOT
            try:
                cli_commands.set_project_root(root)
                first = cli_commands.snapshot()
                self.assertIn("resources/theory/笔记.md", first)
                self.assertNotIn("ignored_venv/huge.py", first)
                self.assertNotIn("dump.bin", first)

                tracked.write_text("v2\n", encoding="utf-8")
                second = cli_commands.snapshot()
                self.assertEqual(cli_commands.changed(first, second), ["resources/theory/笔记.md"])
            finally:
                cli_commands.set_project_root(old_root)

    def test_walkers_and_reconcile_skip_ignored_or_unneeded_scans(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
            (root / "project_hooks").mkdir()
            (root / "project_hooks" / "mod.py").write_text("x = 1\n", encoding="utf-8")
            (root / "project_hooks" / "__pycache__").mkdir()
            (root / "project_hooks" / "__pycache__" / "mod.pyc").write_bytes(b"0")
            (root / "massive_data_dir").mkdir()
            (root / "massive_data_dir" / "big.txt").write_text("skip", encoding="utf-8")

            inputs = [p.relative_to(root).as_posix() for p in software_input_files(root)]
            self.assertEqual(inputs, ["project_hooks/mod.py", "pyproject.toml"])

            (root / "resources" / "data" / "node_modules").mkdir(parents=True)
            (root / "resources" / "data" / "node_modules" / "pkg.json").write_text("{}", encoding="utf-8")
            (root / "resources" / "data" / "real.csv").write_text("a,b\n1,2\n", encoding="utf-8")
            found = [p.relative_to(root).as_posix() for p in files_under(root, "resources")]
            self.assertEqual(found, ["resources/data/real.csv"])

            with patch("project_hooks.infrastructure.system.resource_reconciliation.project_inventory",
                       side_effect=AssertionError("should not scan repo without missing items")):
                plan = reconcile_plan(root, [{"item_id": "d1", "path": "resources/data/real.csv", "status": "active"}])
            self.assertEqual(plan["items"], [])


if __name__ == "__main__":
    unittest.main()
