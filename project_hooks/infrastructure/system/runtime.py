"""Project-local executable runtime selection without UI dependencies."""

from __future__ import annotations

import json
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from ... import EXECUTABLE_NAME, __version__
from ..persistence.atomic_io import atomic_replace, safe_unlink


ACTIVE_ENV = "PROJECT_HOOKS_EXE_ACTIVE"
PORTABLE_ROOT_ENV = "PROJECT_HOOKS_PORTABLE_ROOT"
UPDATE_CHILD_ENV = "PROJECT_HOOKS_UPDATE_CHILD"
DELEGATED_TARGET_ENV = "PROJECT_HOOKS_DELEGATED_EXE"


def _needs_stdin(args: list[str]) -> bool:
    if "agent-hook" in args or "--input-json=-" in args:
        return True
    for i, arg in enumerate(args):
        if arg == "--input-json" and i + 1 < len(args) and args[i + 1] == "-":
            return True
    return False


def _same_executable(first: Path, second: Path) -> bool:
    try:
        return first.samefile(second)
    except OSError:
        return os.path.normcase(os.path.abspath(str(first))) == os.path.normcase(os.path.abspath(str(second)))


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8")


def runtime_root(project_root: Path) -> Path:
    from ..git.worktrees import repository_context
    from ..persistence.project_registry import RegistryError, registry_for
    if (project_root / ".git").exists():
        try:
            registry = registry_for(project_root)
            if registry and registry.setting("unified"):
                return repository_context(project_root).shared_dir / "runtime"
        except (RegistryError, OSError, RuntimeError):
            pass
    return legacy_runtime_root(project_root)


def legacy_runtime_root(project_root: Path) -> Path:
    return project_root.resolve() / ".project_hooks" / "runtime"


def retired_runtime_dir(project_root: Path) -> Path:
    return runtime_root(project_root) / "retired"


def cleanup_retired_executables(project_root: Path) -> int:
    """Best-effort cleanup for retired root launcher copies that are no longer locked."""
    retired = retired_runtime_dir(project_root)
    if not retired.is_dir():
        return 0
    removed = 0
    for entry in retired.iterdir():
        if entry.is_file() and entry.name.startswith("launcher-") and entry.suffix.lower() == ".exe":
            try:
                os.unlink(entry)
                removed += 1
            except OSError:
                pass
    return removed


def replace_root_launcher(project_root: Path, content: bytes, *, expected_digest: str | None = None) -> dict:
    """Safely replace an existing root executable via NTFS rename-to-retired and rollback."""
    root = project_root.resolve()
    target = root / EXECUTABLE_NAME
    if target.is_symlink() or target.is_junction():
        return {"status": "cached-and-selected", "reason": "symlink-root-launcher"}
    if not target.is_file():
        return {"status": "cached-and-selected", "reason": "root-launcher-absent"}
    digest = (expected_digest or hashlib.sha256(content).hexdigest()).lower()
    try:
        old_digest = hashlib.sha256(target.read_bytes()).hexdigest().lower()
    except OSError as exc:
        return {"status": "cached-and-selected", "reason": str(exc)}
    if old_digest == digest:
        return {"status": "already-current", "path": str(target)}
    descriptor, temp_name = tempfile.mkstemp(prefix="workflow-monitor-new-", suffix=".exe", dir=root)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if hashlib.sha256(Path(temp_name).read_bytes()).hexdigest().lower() != digest:
            return {"status": "cached-and-selected", "reason": "staged-digest-mismatch"}
        retired_dir = retired_runtime_dir(root)
        retired_dir.mkdir(parents=True, exist_ok=True)
        retired_path = retired_dir / f"launcher-{old_digest[:12]}-{os.getpid()}-{uuid.uuid4().hex[:8]}.exe"
        try:
            atomic_replace(target, retired_path)
        except OSError as exc:
            return {"status": "cached-and-selected", "reason": str(exc)}
        try:
            atomic_replace(temp_name, target)
        except OSError as exc:
            try:
                atomic_replace(retired_path, target)
            except OSError:
                pass
            return {"status": "cached-and-selected", "reason": str(exc)}
        try:
            os.unlink(retired_path)
        except OSError:
            pass
        return {"status": "replaced-root", "path": str(target)}
    finally:
        safe_unlink(temp_name, ignore_errors=True)


def cached_executable(project_root: Path, version: str, build_id: str | None = None, *, legacy=False) -> Path:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("非法缓存版本")
    folder = (legacy_runtime_root(project_root) if legacy else runtime_root(project_root)) / "executables" / version
    if build_id is not None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", build_id):
            raise ValueError("非法缓存构建 ID")
        folder = folder / "builds" / build_id
    return folder / EXECUTABLE_NAME


def write_pointer(version: str, project_root: Path, executable: Path, *, build_id: str | None = None, legacy=False) -> None:
    from ..git.build_identity import build_identity
    runtime = legacy_runtime_root(project_root) if legacy else runtime_root(project_root)
    runtime_resolved = runtime.resolve()
    pointer_executable = Path(executable).resolve()
    expected = cached_executable(project_root, version, build_id, legacy=legacy).resolve()
    if pointer_executable != expected or not pointer_executable.is_file():
        raise ValueError("更新版本指针只能指向已缓存并校验的版本化 EXE")
    runtime.mkdir(parents=True, exist_ok=True)
    pointer = runtime / "current.json"
    descriptor, name = tempfile.mkstemp(prefix="current-", suffix=".json", dir=runtime)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                {
                    "version": version,
                    "executable": str(pointer_executable),
                    "relative_executable": pointer_executable.relative_to(runtime_resolved).as_posix(),
                    "build_id": build_id,
                    "built_at": build_identity().get("built_at"),
                },
                handle, ensure_ascii=False, indent=2,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        atomic_replace(name, pointer)
    finally:
        safe_unlink(name, ignore_errors=True)


def selected_executable(project_root: Path) -> Path | None:
    marker = project_root / ".git"
    old_pointer = legacy_runtime_root(project_root) / "current.json"
    if marker.is_dir() and not (marker / "commondir").exists() and not old_pointer.is_file():
        pointer = marker / "workflow-monitor" / "runtime" / "current.json"
        if not pointer.is_file():
            return None
    runtime = runtime_root(project_root)
    pointer = runtime / "current.json"
    legacy = False
    if not pointer.is_file() and runtime != legacy_runtime_root(project_root):
        pointer = legacy_runtime_root(project_root) / "current.json"
        legacy = True
    if not pointer.is_file():
        return None
    try:
        data = json.loads(pointer.read_text(encoding="utf-8"))
        selected = str(data["version"])
        runtime_resolved = (legacy_runtime_root(project_root) if legacy else runtime).resolve()
        expected = cached_executable(project_root, selected, data.get("build_id"), legacy=legacy).resolve()
        expected_relative = expected.relative_to(runtime_resolved)
        raw_rel = data.get("relative_executable")
        if raw_rel is not None and str(raw_rel) != expected_relative.as_posix():
            return None
        raw_executable = data.get("executable")
        if raw_executable:
            configured = Path(str(raw_executable))
            if configured.resolve() == expected:
                executable = expected
            else:
                suffix = ("runtime", *expected_relative.parts)
                if (len(configured.parts) >= len(suffix)
                        and tuple(p.casefold() for p in configured.parts[-len(suffix):])
                        == tuple(p.casefold() for p in suffix)):
                    executable = expected
                else:
                    return None
        else:
            executable = expected
        selected_key = tuple(int(part) for part in selected.split("."))
        bundled_key = tuple(int(part) for part in __version__.split("."))
    except (KeyError, OSError, ValueError, TypeError):
        return None
    if selected_key < bundled_key or not executable.is_file():
        return None
    if selected_key == bundled_key:
        from ..git.build_identity import build_identity
        bundled = build_identity()
        if (bundled.get("channel") == "test" and bundled.get("built_at")
                and str(data.get("built_at") or "") < bundled["built_at"]):
            return None
    if data.get("build_id"):
        try:
            digest = (executable.parent / ".exe-sha256").read_text(encoding="ascii").strip()
            if hashlib.sha256(executable.read_bytes()).hexdigest() != digest:
                return None
        except OSError:
            return None
    if _same_executable(executable, Path(sys.executable)):
        return None
    return executable


def run_selected_executable(args: list[str], *, portable_root: Path) -> int | None:
    if (not is_frozen() or os.environ.get(UPDATE_CHILD_ENV) or "_apply-update" in args
            or "--from-exe" in args or "build-notes" in args):
        return None
    if os.environ.get(ACTIVE_ENV):
        # Version probes set ACTIVE without a launched project's context.
        if not os.environ.get(PORTABLE_ROOT_ENV) or runtime_root(portable_root) == legacy_runtime_root(portable_root):
            return None
        if (os.environ.get(DELEGATED_TARGET_ENV)
                and _same_executable(Path(os.environ[DELEGATED_TARGET_ENV]), Path(sys.executable))
                and _same_executable(Path(os.environ[PORTABLE_ROOT_ENV]), portable_root.resolve())):
            return None
    executable = selected_executable(portable_root)
    if executable is None:
        return None
    env = os.environ.copy()
    env[ACTIVE_ENV] = "1"
    env[PORTABLE_ROOT_ENV] = str(portable_root.resolve())
    env[DELEGATED_TARGET_ENV] = str(executable.resolve())
    completed = subprocess.run(
        [str(executable), *args],
        env=env,
        stdin=None if _needs_stdin(args) else subprocess.DEVNULL,
        check=False,
    )
    return completed.returncode


def shared_entrypoint(root: Path) -> Path:
    """Find the project's stable launcher for hooks and event merges."""
    import shutil
    from ..git.worktrees import list_worktrees
    primary = Path(list_worktrees(root)[0]["path"])
    launcher = primary / EXECUTABLE_NAME
    if not launcher.is_file():
        descriptor, temporary = tempfile.mkstemp(prefix="launcher-", suffix=".tmp", dir=primary)
        os.close(descriptor)
        try:
            shutil.copy2(sys.executable, temporary)
            atomic_replace(temporary, launcher)
        finally:
            safe_unlink(temporary, ignore_errors=True)
    return launcher
