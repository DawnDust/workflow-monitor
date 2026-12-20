from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks.infrastructure.git.worktrees import invoke_workflow
from project_hooks.infrastructure.persistence.atomic_io import (
    atomic_replace,
    publish_exclusive_file,
    safe_unlink,
)
from project_hooks.infrastructure.persistence.store import event_lock
from project_hooks.infrastructure.persistence.transaction import MutationLockError, _pid_alive, _publish_lock, mutation_lock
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

    def test_mutation_lock_enforces_deadline_with_repeated_stale_locks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            lock_path = state_dir / "mutation.lock"
            stale_owner = {"pid": 999999, "command": "crashed", "status": "stale"}

            def always_occupied(_path, _metadata):
                lock_path.write_text('{"pid":999999,"command":"crashed"}\n', encoding="utf-8")
                return False

            with (
                patch("project_hooks.infrastructure.persistence.transaction._publish_lock", side_effect=always_occupied),
                patch("project_hooks.infrastructure.persistence.transaction.read_writer_lock", return_value=stale_owner),
            ):
                with self.assertRaises(MutationLockError):
                    with mutation_lock(state_dir, command="test", timeout=0.05):
                        pass

    def test_pid_alive_distinguishes_current_and_missing_pid(self) -> None:
        self.assertTrue(_pid_alive(os.getpid()))
        self.assertFalse(_pid_alive(0))
        self.assertFalse(_pid_alive(-1))
        proc = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True)
        exited_pid = int(proc.stdout.strip())
        self.assertFalse(_pid_alive(exited_pid))

    def test_event_lock_reclaims_dead_pid_immediately_and_respects_deadline(self) -> None:
        from project_hooks.core.errors import StoreError

        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            lock_path = state_dir / "maintenance.lock"
            proc = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True)
            dead_pid = int(proc.stdout.strip())
            lock_path.write_text(f"{dead_pid} 9999999999", encoding="utf-8")

            with event_lock(state_dir, timeout=0.1):
                self.assertTrue(lock_path.exists())
            self.assertFalse(lock_path.exists())

            lock_path.write_text(f"{os.getpid()} 9999999999", encoding="utf-8")
            with self.assertRaises(StoreError):
                with event_lock(state_dir, timeout=0.05):
                    pass

    def test_invoke_workflow_uses_devnull_stdin_and_enforces_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "project_hooks.infrastructure.git.worktrees.workflow_command",
                return_value=([sys.executable, "-c", "import time; time.sleep(2)"], os.environ.copy()),
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    invoke_workflow(root, ["version"], timeout=0.1)

            with patch(
                "project_hooks.infrastructure.git.worktrees.workflow_command",
                return_value=([sys.executable, "-c", "import sys; print(len(sys.stdin.read()))"], os.environ.copy()),
            ):
                res = invoke_workflow(root, ["version"], timeout=5)
                self.assertEqual(res.returncode, 0)
                self.assertEqual(res.stdout.strip(), "0")

    def test_build_identity_git_calls_use_devnull_stdin(self) -> None:
        from project_hooks.infrastructure.git import build_identity

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "project_hooks.infrastructure.git.build_identity.subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 0, stdout="abc123\n"),
            ) as run_mock:
                self.assertEqual(build_identity._git(root, "rev-parse", "HEAD"), "abc123")
                self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)

            with patch(
                "project_hooks.infrastructure.git.build_identity.subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 0, stdout=b"a.py\0b.py\0"),
            ) as run_mock:
                self.assertEqual(build_identity._untracked_paths(root), ["a.py", "b.py"])
                self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_updater_subprocess_calls_use_devnull_stdin_and_timeout_guard(self) -> None:
        import urllib.error
        from project_hooks.infrastructure.system import updater

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / "workflow-monitor.exe"
            exe.write_bytes(b"fake-exe-binary")

            with (
                patch(
                    "urllib.request.urlopen",
                    side_effect=urllib.error.HTTPError("https://example.invalid", 404, "Not Found", {}, None),
                ),
                patch(
                    "project_hooks.infrastructure.system.updater.subprocess.run",
                    return_value=subprocess.CompletedProcess(["gh"], 0, stdout='{"tag_name": "v1.0.0"}'),
                ) as run_mock,
            ):
                release = updater._load_release_api("https://example.invalid", "repos/a/b/releases/latest")
                self.assertEqual(release["tag_name"], "v1.0.0")
                self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(run_mock.call_args.kwargs["timeout"], 15)

            with patch(
                "project_hooks.infrastructure.system.updater.subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 0, stdout=b"project_hooks\\x.py\0"),
            ) as run_mock:
                self.assertEqual(updater._git_paths(root, "ls-files"), ["project_hooks/x.py"])
                self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)

            report = {
                "application_version": "99.0.0",
                "schema_version": updater.SCHEMA_VERSION,
                "event_schema": {"minimum": 1, "maximum": updater.SCHEMA_VERSION},
                "template_version": 18,
                "template_hashes": updater.template_hashes(),
                "build_identity": {"build_id": "test-build-id", "mode": "frozen"},
            }
            with patch(
                "project_hooks.infrastructure.system.updater.subprocess.run",
                return_value=subprocess.CompletedProcess([str(exe)], 0, stdout=json.dumps(report)),
            ) as run_mock:
                parsed = updater.inspect_executable(exe, root)
                self.assertEqual(parsed["application_version"], "99.0.0")
                self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)

            with (
                patch("project_hooks.infrastructure.system.updater.inspect_executable", return_value=report),
                patch("project_hooks.infrastructure.system.updater.preflight_update"),
                patch("project_hooks.infrastructure.system.updater.validate_project_event_schema"),
                patch("project_hooks.infrastructure.system.updater.project_version", return_value=None),
                patch("project_hooks.infrastructure.system.updater.exe_matches_repository", return_value=True),
                patch(
                    "project_hooks.infrastructure.system.updater._template_preview",
                    return_value={"changed": [], "conflicts": []},
                ),
                patch("project_hooks.infrastructure.system.updater.cache_executable", return_value=exe),
            ):
                with patch(
                    "project_hooks.infrastructure.system.updater.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        [str(exe)],
                        0,
                        stdout=json.dumps({"running_build_id": "test-build-id"}),
                    ),
                ) as run_mock:
                    result = updater.run_local_update(root, exe)
                    self.assertEqual(result["running_build_id"], "test-build-id")
                    self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)
                    self.assertEqual(run_mock.call_args.kwargs["timeout"], 120)

                with patch(
                    "project_hooks.infrastructure.system.updater.subprocess.run",
                    side_effect=subprocess.TimeoutExpired(cmd=str(exe), timeout=120),
                ):
                    with self.assertRaisesRegex(updater.UpdateError, "本地 EXE 升级执行超时，原运行指针保留"):
                        updater.run_local_update(root, exe)

    def test_automatic_verification_timeout_cleanup_hardens_taskkill(self) -> None:
        from unittest.mock import MagicMock
        from project_hooks.infrastructure.system import automatic_verification

        config = {"verification_commands": {"fast": {"argv": [sys.executable, "-c", "pass"], "timeout_seconds": 0.05}}}
        verification = {"problems": [{"suite": "fast"}], "profile": "auto"}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side_effect in (
                subprocess.CompletedProcess(["taskkill"], 0),
                subprocess.TimeoutExpired(cmd="taskkill", timeout=15),
                OSError("taskkill missing"),
            ):
                process = MagicMock()
                process.pid = 43210
                process.poll.return_value = None
                process.wait.side_effect = [subprocess.TimeoutExpired(cmd="fast", timeout=0.05), None]

                with (
                    patch("project_hooks.infrastructure.system.automatic_verification.verification_fingerprint", return_value="fp"),
                    patch("project_hooks.infrastructure.system.automatic_verification.git_head", return_value="head"),
                    patch("project_hooks.infrastructure.system.automatic_verification.os.name", "nt"),
                    patch("project_hooks.infrastructure.system.automatic_verification.subprocess.Popen", return_value=process),
                    patch("project_hooks.infrastructure.system.automatic_verification.time.monotonic", side_effect=[0.0, 1.0]),
                    patch(
                        "project_hooks.infrastructure.system.automatic_verification.subprocess.run",
                        side_effect=[side_effect],
                    ) as run_mock,
                ):
                    with self.assertRaisesRegex(RuntimeError, "fast 验证超时"):
                        automatic_verification.run_missing(root, "task-1", config, verification)

                    run_mock.assert_called_once()
                    self.assertEqual(run_mock.call_args.args[0], ["taskkill", "/PID", "43210", "/T", "/F"])
                    self.assertEqual(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)
                    self.assertEqual(run_mock.call_args.kwargs["timeout"], 15)

    def test_start_validation_and_rollback_leave_no_zombie_starting_rows(self) -> None:
        from project_hooks import __version__
        from project_hooks.infrastructure.git import client as git
        from project_hooks.infrastructure.persistence.project_registry import registry_for
        from project_hooks.infrastructure.system.multi_worktree import enable
        from project_hooks.infrastructure.system.project_manager import initialize_project
        from project_hooks.ui.cli import entrypoint

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "proj"
            root.mkdir()
            git.run(root, ["init", "-b", "main"])
            git.run(root, ["config", "user.name", "Test"])
            git.run(root, ["config", "user.email", "test@example.invalid"])
            initialize_project(root, __version__, unified=False)
            git.run(root, ["-c", "core.hooksPath=", "add", "."])
            git.run(root, ["-c", "core.hooksPath=", "commit", "-m", "baseline"])
            enable(root, apply=True)
            registry = registry_for(root)
            self.assertIsNotNone(registry)

            old_root = cli_commands.ROOT
            try:
                # 1. Invalid --depends-on fails before reserving any row.
                rc = entrypoint.main([
                    "--project", str(root), "start", "--track", "stable",
                    "--scope", "bad-dep", "--depends-on", "bad-ref", "--compact",
                ])
                self.assertEqual(rc, 1)
                self.assertEqual(registry.tasks(), [])

                # 2. Invalid --stage new on stable fails before reserving any row.
                rc = entrypoint.main([
                    "--project", str(root), "start", "--track", "stable",
                    "--scope", "bad-stage", "--stage", "new", "--compact",
                ])
                self.assertEqual(rc, 1)
                self.assertEqual(registry.tasks(), [])

                # 3. Failure AFTER _reserved_inplace and BEFORE task.started rolls back the starting row.
                with patch("project_hooks.ui.cli.entrypoint.start_task", side_effect=cli_commands.WorkflowError("boom before started")):
                    rc = entrypoint.main([
                        "--project", str(root), "start", "--track", "stable",
                        "--scope", "rollback-me", "--compact",
                    ])
                self.assertEqual(rc, 1)
                self.assertIsNone(registry.active(root))
                self.assertEqual(registry.tasks(), [])
            finally:
                cli_commands.set_project_root(old_root)

    def test_pre_commit_allows_active_task_without_prior_report_checkpoint(self) -> None:
        from project_hooks import __version__
        from project_hooks.infrastructure.git import client as git
        from project_hooks.infrastructure.system.project_manager import initialize_project
        from project_hooks.ui.cli import entrypoint

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "proj"
            root.mkdir()
            git.run(root, ["init", "-b", "main"])
            git.run(root, ["config", "user.name", "Test"])
            git.run(root, ["config", "user.email", "test@example.invalid"])
            initialize_project(root, __version__, unified=False)
            git.run(root, ["-c", "core.hooksPath=", "add", "."])
            git.run(root, ["-c", "core.hooksPath=", "commit", "-m", "baseline"])

            old_root = cli_commands.ROOT
            try:
                rc = entrypoint.main([
                    "--project", str(root), "start", "--track", "stable",
                    "--scope", "no-report-commit", "--git-commit", "never", "--compact",
                ])
                self.assertEqual(rc, 0)
                cli_commands.set_project_root(root)
                self.assertFalse(cli_commands.read_active()["state_updated"])
                (root / "notes.txt").write_text("clean note\n", encoding="utf-8")
                git.run(root, ["add", "notes.txt"])
                # Should succeed without requiring prior `report` checkpoint.
                cli_commands.pre_commit_check()
                # Privacy check must still reject staged secrets.
                (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
                git.run(root, ["add", ".env"])
                with self.assertRaises(cli_commands.WorkflowError):
                    cli_commands.pre_commit_check()
            finally:
                cli_commands.set_project_root(old_root)

    def test_snapshot_and_work_content_fingerprint_fast_path_and_racy_guard(self) -> None:
        import time
        from project_hooks.infrastructure.system import verification

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            stable = root / "stable.txt"
            stable.write_text("unchanged\n", encoding="utf-8")
            old_ts = time.time() - 10
            os.utime(stable, (old_ts, old_ts))

            racy = root / "racy.txt"
            racy.write_text("aa\n", encoding="utf-8")

            old_root = cli_commands.ROOT
            try:
                cli_commands.set_project_root(root)
                baseline = cli_commands.snapshot()
                expected_fp = verification.work_content_fingerprint(root)

                # Non-racy file matching baseline (size, mtime_ns) skips sha256().
                with patch("project_hooks.ui.cli.commands.sha256", wraps=cli_commands.sha256) as hash_spy:
                    snap_fast = cli_commands.snapshot(baseline)
                hashed_names = [call.args[0].name for call in hash_spy.call_args_list]
                self.assertNotIn("stable.txt", hashed_names)
                self.assertIn("racy.txt", hashed_names)
                self.assertEqual(snap_fast, baseline)

                # Same-size mutation on a recent (racy) file MUST still be detected.
                racy.write_text("bb\n", encoding="utf-8")
                snap_after = cli_commands.snapshot(baseline)
                self.assertEqual(cli_commands.changed(baseline, snap_after), ["racy.txt"])

                # Per-invocation cache reuses exact work_content_fingerprint digest.
                racy.write_text("aa\n", encoding="utf-8")
                with verification.invocation_fingerprint_cache(root):
                    verification.record_invocation_baseline(baseline)
                    first_fp = verification.work_content_fingerprint(root)
                    with patch("project_hooks.infrastructure.system.verification.work_content_files",
                               side_effect=AssertionError("should reuse cached fingerprint")):
                        second_fp = verification.work_content_fingerprint(root)
                self.assertEqual(first_fp, expected_fp)
                self.assertEqual(second_fp, expected_fp)
            finally:
                cli_commands.set_project_root(old_root)


if __name__ == "__main__":
    unittest.main()
