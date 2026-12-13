from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from project_hooks import EXECUTABLE_NAME, __version__
from project_hooks.infrastructure.system import runtime


def _write_cached_exe(runtime_dir: Path, version: str, build_id: str | None, payload: bytes = b"exe-bytes") -> Path:
    folder = runtime_dir / "executables" / version
    if build_id is not None:
        folder = folder / "builds" / build_id
    folder.mkdir(parents=True, exist_ok=True)
    exe_path = folder / EXECUTABLE_NAME
    exe_path.write_bytes(payload)
    if build_id is not None:
        (folder / ".exe-sha256").write_text(hashlib.sha256(payload).hexdigest() + "\n", encoding="ascii")
    return exe_path


class RuntimeDelegationTests(unittest.TestCase):
    def test_needs_stdin_matrix(self) -> None:
        cases = [
            (["start"], False),
            (["end"], False),
            (["context"], False),
            (["version"], False),
            (["agent-hook"], True),
            (["agent-hook", "--event", "post"], True),
            (["start", "--input-json", "-"], True),
            (["start", "--input-json=-"], True),
            (["start", "--input-json", "file.json"], False),
            (["start", "--input-json"], False),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(runtime._needs_stdin(args), expected)

    def test_run_selected_executable_stdin_and_delegated_target_env(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            portable_root = Path(directory) / "repo"
            portable_root.mkdir()
            target_exe = Path(directory) / "cached" / EXECUTABLE_NAME
            target_exe.parent.mkdir(parents=True)
            target_exe.write_bytes(b"target")

            clean_env = {
                key: value
                for key, value in os.environ.items()
                if key not in {
                    runtime.ACTIVE_ENV,
                    runtime.PORTABLE_ROOT_ENV,
                    runtime.UPDATE_CHILD_ENV,
                    runtime.DELEGATED_TARGET_ENV,
                }
            }
            cases = [
                (["start"], subprocess.DEVNULL),
                (["agent-hook"], None),
                (["start", "--input-json", "-"], None),
                (["start", "--input-json=-"], None),
            ]
            for args, expected_stdin in cases:
                with self.subTest(args=args):
                    with (
                        patch.dict(os.environ, clean_env, clear=True),
                        patch.object(runtime, "is_frozen", return_value=True),
                        patch.object(runtime, "selected_executable", return_value=target_exe),
                        patch.object(runtime.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as mock_run,
                    ):
                        code = runtime.run_selected_executable(args, portable_root=portable_root)
                    self.assertEqual(code, 0)
                    mock_run.assert_called_once()
                    call_args, call_kwargs = mock_run.call_args
                    self.assertEqual(call_args[0], [str(target_exe), *args])
                    self.assertEqual(call_kwargs["stdin"], expected_stdin)
                    self.assertFalse(call_kwargs["check"])
                    spawned_env = call_kwargs["env"]
                    self.assertEqual(spawned_env[runtime.ACTIVE_ENV], "1")
                    self.assertEqual(spawned_env[runtime.PORTABLE_ROOT_ENV], str(portable_root.resolve()))
                    self.assertEqual(spawned_env[runtime.DELEGATED_TARGET_ENV], str(target_exe.resolve()))

    def test_run_selected_executable_short_circuits_in_delegated_child(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            portable_root = Path(directory) / "repo"
            unified_runtime = portable_root / ".git" / "workflow-monitor" / "runtime"
            unified_runtime.mkdir(parents=True)
            current_exe = Path(sys.executable).resolve()

            env = {
                runtime.ACTIVE_ENV: "1",
                runtime.PORTABLE_ROOT_ENV: str(portable_root.resolve()),
                runtime.DELEGATED_TARGET_ENV: str(current_exe),
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(runtime, "is_frozen", return_value=True),
                patch.object(runtime, "runtime_root", return_value=unified_runtime),
                patch.object(runtime, "selected_executable", side_effect=AssertionError("should not be called")),
            ):
                self.assertIsNone(runtime.run_selected_executable(["start"], portable_root=portable_root))

    def test_selected_executable_returns_none_on_samefile_oserror_with_matching_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_root = Path(directory) / "repo"
            legacy_runtime = runtime.legacy_runtime_root(project_root)
            exe_path = _write_cached_exe(legacy_runtime, __version__, "build-same")
            with patch("project_hooks.infrastructure.git.build_identity.build_identity", return_value={"built_at": ""}):
                runtime.write_pointer(__version__, project_root, exe_path, build_id="build-same", legacy=True)

            with (
                patch.object(sys, "executable", str(exe_path).upper()),
                patch.object(Path, "samefile", side_effect=OSError("samefile failed")),
            ):
                self.assertIsNone(runtime.selected_executable(project_root))

    def test_selected_executable_relocated_pointer_and_tamper_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_root = Path(directory) / "new_dir"
            unified_runtime = project_root / ".git" / "workflow-monitor" / "runtime"
            unified_runtime.mkdir(parents=True)
            build_id = "build-reloc"
            exe_path = _write_cached_exe(unified_runtime, __version__, build_id)

            with (
                patch.object(runtime, "runtime_root", return_value=unified_runtime),
                patch("project_hooks.infrastructure.git.build_identity.build_identity", return_value={"built_at": ""}),
            ):
                runtime.write_pointer(__version__, project_root, exe_path, build_id=build_id)
                pointer_path = unified_runtime / "current.json"
                pointer_data = json.loads(pointer_path.read_text(encoding="utf-8"))
                expected_rel = f"executables/{__version__}/builds/{build_id}/{EXECUTABLE_NAME}"
                self.assertEqual(pointer_data["relative_executable"], expected_rel)

                # Relocated repo pointer with matching suffix and valid .exe-sha256 is accepted.
                relocated = dict(pointer_data)
                relocated["executable"] = str(
                    Path(directory)
                    / "old_dir"
                    / ".git"
                    / "workflow-monitor"
                    / "runtime"
                    / "executables"
                    / __version__
                    / "builds"
                    / build_id
                    / EXECUTABLE_NAME
                )
                pointer_path.write_text(json.dumps(relocated), encoding="utf-8")
                self.assertEqual(runtime.selected_executable(project_root), exe_path.resolve())

                # Tampered external executable path is rejected.
                tampered = dict(pointer_data)
                tampered["executable"] = str(Path(directory) / "evil" / EXECUTABLE_NAME)
                pointer_path.write_text(json.dumps(tampered), encoding="utf-8")
                self.assertIsNone(runtime.selected_executable(project_root))

                # Mismatched relative_executable is rejected (with relocated or exact path).
                mismatched_rel = dict(relocated)
                mismatched_rel["relative_executable"] = f"executables/{__version__}/builds/other/{EXECUTABLE_NAME}"
                pointer_path.write_text(json.dumps(mismatched_rel), encoding="utf-8")
                self.assertIsNone(runtime.selected_executable(project_root))

    def test_replace_root_launcher_replaces_already_current_absent_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_root = Path(directory) / "repo"
            project_root.mkdir()
            root_exe = project_root / EXECUTABLE_NAME
            new_bytes = b"new-executable-payload"
            old_bytes = b"old-executable-payload"

            # Absent root launcher: never creates one.
            absent = runtime.replace_root_launcher(project_root, new_bytes)
            self.assertEqual(absent["status"], "cached-and-selected")
            self.assertFalse(root_exe.exists())

            # Existing root launcher with old bytes -> replaced-root.
            root_exe.write_bytes(old_bytes)
            replaced = runtime.replace_root_launcher(project_root, new_bytes)
            self.assertEqual(replaced["status"], "replaced-root")
            self.assertEqual(root_exe.read_bytes(), new_bytes)

            # Identical bytes -> already-current.
            current = runtime.replace_root_launcher(project_root, new_bytes)
            self.assertEqual(current["status"], "already-current")

            # Simulated OSError during second atomic_replace rolls back original launcher.
            root_exe.write_bytes(old_bytes)
            real_replace = runtime.atomic_replace
            calls = {"count": 0}

            def failing_second_replace(src, dst, *args, **kwargs):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise OSError("simulated replace failure")
                return real_replace(src, dst, *args, **kwargs)

            with patch.object(runtime, "atomic_replace", side_effect=failing_second_replace):
                rolled_back = runtime.replace_root_launcher(project_root, new_bytes)
            self.assertEqual(rolled_back["status"], "cached-and-selected")
            self.assertEqual(root_exe.read_bytes(), old_bytes)

    def test_cleanup_retired_executables_removes_launcher_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_root = Path(directory) / "repo"
            retired_dir = project_root / ".project_hooks" / "runtime" / "retired"
            retired_dir.mkdir(parents=True)
            launcher_retired = retired_dir / "launcher-abc123.exe"
            migration_retired = retired_dir / ("a" * 64 + ".exe")
            launcher_retired.write_bytes(b"old-launcher")
            migration_retired.write_bytes(b"migration-backup")

            removed = runtime.cleanup_retired_executables(project_root)
            self.assertEqual(removed, 1)
            self.assertFalse(launcher_retired.exists())
            self.assertTrue(migration_retired.exists())
