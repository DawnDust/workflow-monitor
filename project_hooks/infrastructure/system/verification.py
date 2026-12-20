"""Task-scoped test receipts and deterministic software-input fingerprints."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from ..config_paths import read_project_config
from ..persistence.active_task import atomic_write_json, load_active_state


SOFTWARE_INPUT_PREFIXES = (
    "project_hooks/",
    "scripts/",
    "tests/",
    ".github/",
    ".githooks/",
)
SOFTWARE_INPUT_FILES = {
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "workflow-monitor.spec",
    "maintenance/PHYSICS_RESEARCH_ROADMAP.md",
    "maintenance/RESEARCH_UNDERSTANDING_GUIDE.md", "TEST_BUILD_NOTES.md",
}
EXCLUDED_PARTS = {
    ".git", ".project_hooks", "__pycache__", ".pytest_cache", ".venv",
    "build", "dist", "site", "htmlcov", "node_modules",
}
WORK_CONTENT_EXCLUDED = {"maintenance/events.jsonl"}
RACY_WINDOW_NS = 2_000_000_000

_INVOCATION_STATE = threading.local()


def _active_cache() -> dict | None:
    return getattr(_INVOCATION_STATE, "cache", None)


@contextmanager
def invocation_fingerprint_cache(root: Path | None = None):
    """Cache file hashes, snapshots, and work fingerprints within one CLI invocation."""
    previous = _active_cache()
    _INVOCATION_STATE.cache = {
        "root": root.resolve() if root is not None else None,
        "file_hashes": {},
        "work_fingerprints": {},
        "snapshots": {},
        "baseline": None,
    }
    try:
        yield _INVOCATION_STATE.cache
    finally:
        _INVOCATION_STATE.cache = previous


def invalidate_fingerprint_cache() -> None:
    cache = _active_cache()
    if cache is None:
        return
    cache["file_hashes"].clear()
    cache["work_fingerprints"].clear()
    cache["snapshots"].clear()


def invalidate_snapshot_cache(*, clear_paths: tuple[str, ...] = ()) -> None:
    cache = _active_cache()
    if cache is None:
        return
    cache["snapshots"].clear()
    if clear_paths:
        file_hashes = cache["file_hashes"]
        for key in list(file_hashes):
            if key[0] in clear_paths:
                file_hashes.pop(key, None)


def record_invocation_baseline(baseline: dict[str, dict] | None) -> None:
    cache = _active_cache()
    if cache is not None and baseline is not None:
        cache["baseline"] = baseline


def is_stat_fresh_for_baseline(stat: os.stat_result, entry: dict | None, now_ns: int | None = None) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("size") != stat.st_size or entry.get("mtime_ns") != stat.st_mtime_ns:
        return False
    if stat.st_mtime_ns < 0:
        return False
    current_ns = time.time_ns() if now_ns is None else now_ns
    return (current_ns - stat.st_mtime_ns) >= RACY_WINDOW_NS


def get_cached_file_sha256(root: Path, relative: str, stat: os.stat_result) -> str | None:
    cache = _active_cache()
    if cache is None:
        return None
    if cache["root"] is not None and cache["root"] != root.resolve():
        return None
    return cache["file_hashes"].get((relative, stat.st_size, stat.st_mtime_ns))


def put_cached_file_sha256(root: Path, relative: str, stat: os.stat_result, digest_hex: str) -> None:
    cache = _active_cache()
    if cache is None:
        return
    if cache["root"] is not None and cache["root"] != root.resolve():
        return
    cache["file_hashes"][(relative, stat.st_size, stat.st_mtime_ns)] = digest_hex


def get_cached_snapshot(root: Path) -> dict[str, dict] | None:
    cache = _active_cache()
    if cache is None:
        return None
    return cache["snapshots"].get(root.resolve())


def put_cached_snapshot(root: Path, data: dict[str, dict]) -> None:
    cache = _active_cache()
    if cache is None:
        return
    cache["snapshots"][root.resolve()] = data


def _load_project_config(root: Path | None) -> dict:
    if root is None:
        return {}
    try:
        return read_project_config(root)
    except (OSError, ValueError):
        return {}


def _configured_verification_commands(config: dict | None) -> dict:
    commands = (config or {}).get("verification_commands")
    return commands if isinstance(commands, dict) else {}


def verification_input_rules(
    root: Path | None = None, *, config: dict | None = None,
) -> tuple[tuple[str, ...], set[str]]:
    cfg = config if config is not None else _load_project_config(root)
    custom = cfg.get("verification_inputs")
    if isinstance(custom, dict):
        raw_prefixes = custom.get("prefixes")
        raw_files = custom.get("files")
        prefixes = tuple(
            str(prefix).replace("\\", "/").lstrip("./").rstrip("/") + "/"
            for prefix in (raw_prefixes if isinstance(raw_prefixes, (list, tuple)) else ())
            if str(prefix).strip()
        )
        files = {
            str(item).replace("\\", "/").lstrip("./")
            for item in (raw_files if isinstance(raw_files, (list, tuple, set)) else ())
            if str(item).strip()
        }
        return prefixes, files
    return SOFTWARE_INPUT_PREFIXES, set(SOFTWARE_INPUT_FILES)


def _format_suite_command(suite: str, config: dict | None = None) -> str:
    spec = _configured_verification_commands(config).get(suite)
    if isinstance(spec, dict):
        argv = spec.get("argv")
        if isinstance(argv, list) and argv and all(isinstance(part, str) and part for part in argv):
            return " ".join(argv)
    return f"python scripts/run_tests.py {suite}"


def is_software_input(
    relative: str, *, root: Path | None = None, config: dict | None = None,
) -> bool:
    prefixes, files = verification_input_rules(root, config=config)
    path = relative.replace("\\", "/").lstrip("./")
    return path in files or path.startswith(prefixes)


def software_input_files(root: Path, *, config: dict | None = None) -> list[Path]:
    prefixes, files_set = verification_input_rules(root, config=config)
    result: list[Path] = []
    for rel in files_set:
        candidate = root / rel
        if candidate.is_file():
            result.append(candidate)
    ignored = EXCLUDED_PARTS | {".worktrees"}
    for prefix in prefixes:
        base_dir = root / prefix.rstrip("/")
        if not base_dir.is_dir() or base_dir.is_symlink() or base_dir.is_junction():
            continue
        for directory, children, files in os.walk(base_dir, followlinks=False):
            dir_path = Path(directory)
            children[:] = [
                name for name in children
                if name not in ignored
                and not (dir_path / name).is_symlink()
                and not (dir_path / name).is_junction()
            ]
            for file in files:
                path = dir_path / file
                if not path.is_symlink() and path.is_file() and is_software_input(
                    path.relative_to(root).as_posix(), root=root, config=config,
                ):
                    result.append(path)
    return sorted(result, key=lambda item: item.relative_to(root).as_posix())


def verification_fingerprint(root: Path, *, config: dict | None = None) -> str:
    cfg = config if config is not None else _load_project_config(root)
    digest = hashlib.sha256()
    for path in software_input_files(root, config=cfg):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def work_content_files(root: Path) -> list[Path]:
    """Return tracked and non-ignored untracked project content."""
    completed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False,
    )
    if completed.returncode != 0:
        return []
    result: list[Path] = []
    for raw in completed.stdout.split(b"\0"):
        if not raw:
            continue
        relative = raw.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        path = root / relative
        if relative in WORK_CONTENT_EXCLUDED or relative.startswith(".worktrees/") or not path.is_file():
            continue
        result.append(path)
    return sorted(result, key=lambda item: item.relative_to(root).as_posix())


def work_content_fingerprint(root: Path, *, baseline: dict[str, dict] | None = None) -> str:
    resolved_root = root.resolve()
    cache = _active_cache()
    if cache is not None and resolved_root in cache["work_fingerprints"]:
        return cache["work_fingerprints"][resolved_root]
    active_baseline = baseline if baseline is not None else (
        cache["baseline"] if cache is not None and (cache["root"] is None or cache["root"] == resolved_root) else None
    )
    now_ns = time.time_ns()
    digest = hashlib.sha256()
    for path in work_content_files(root):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8", errors="surrogateescape") + b"\0")
        stat = path.stat()
        cached_hex = get_cached_file_sha256(root, relative, stat)
        if cached_hex is not None:
            digest.update(bytes.fromhex(cached_hex))
            continue
        entry = active_baseline.get(relative) if isinstance(active_baseline, dict) else None
        if isinstance(entry, dict) and entry.get("sha256") and is_stat_fresh_for_baseline(stat, entry, now_ns):
            digest_hex = entry["sha256"]
            put_cached_file_sha256(root, relative, stat, digest_hex)
            digest.update(bytes.fromhex(digest_hex))
            continue
        file_digest = hashlib.sha256(path.read_bytes())
        put_cached_file_sha256(root, relative, stat, file_digest.hexdigest())
        digest.update(file_digest.digest())
    result = digest.hexdigest()
    if cache is not None:
        cache["work_fingerprints"][resolved_root] = result
    return result


def git_head(root: Path) -> str | None:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
        errors="replace", capture_output=True, timeout=60, check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else None


def active_task(root: Path) -> dict | None:
    try:
        config = read_project_config(root)
    except (OSError, ValueError):
        return None
    state = load_active_state(root / config.get("state_dir", ".project_hooks"))
    return state.get("record") if state else None


def receipt_directory(root: Path, task_id: str) -> Path:
    return root / ".project_hooks/test-receipts" / task_id


def write_test_receipt(
    root: Path, *, suite: str, result: str, tests: int, failures: int,
    coverage: float | None, started_at: str, finished_at: str,
    started_identity: dict | None = None,
) -> dict | None:
    task = active_task(root)
    if task is None:
        return None
    runner = root / "scripts/run_tests.py"
    receipt = {
        "task_id": task["task_id"],
        "suite": suite,
        "result": result,
        "tests": int(tests),
        "failures": int(failures),
        "coverage": coverage,
        "started_at": started_at,
        "finished_at": finished_at,
        "head": git_head(root),
        "runner_hash": hashlib.sha256(runner.read_bytes()).hexdigest() if runner.is_file() else None,
        "fingerprint": verification_fingerprint(root),
    }
    if started_identity is not None and any(receipt.get(key) != value for key, value in started_identity.items()):
        receipt["result"] = "failed"
        receipt["failures"] = max(1, receipt["failures"])
        receipt["input_changed"] = True
    atomic_write_json(receipt_directory(root, task["task_id"]) / f"{suite}.json", receipt)
    return receipt


def load_test_receipts(root: Path, task_id: str) -> list[dict]:
    directory = receipt_directory(root, task_id)
    receipts: list[dict] = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            item = {"suite": path.stem, "result": "invalid"}
        item["path"] = path.relative_to(root).as_posix()
        receipts.append(item)
    return receipts


def receipt_summary(receipt: dict) -> dict:
    return {
        key: receipt.get(key) for key in (
            "task_id", "suite", "result", "tests", "failures", "coverage",
            "started_at", "finished_at", "head", "runner_hash", "fingerprint",
        )
    }


def required_suites(
    profile: str, changed_paths: list[str], *, root: Path | None = None, config: dict | None = None,
) -> list[str]:
    if root is not None or config is not None:
        cfg = config if config is not None else _load_project_config(root)
        commands = _configured_verification_commands(cfg)
        if not commands:
            return []
        if profile == "release":
            selected = [suite for suite in ("fast", "release") if suite in commands]
            return selected or list(commands.keys())
        if any(is_software_input(path, root=root, config=cfg) for path in changed_paths):
            selected = [suite for suite in ("fast", "full") if suite in commands]
            return selected or list(commands.keys())
        return []
    if profile == "release":
        return ["fast", "release"]
    if any(is_software_input(path) for path in changed_paths):
        return ["fast", "full"]
    return []


def changed_paths_from_baseline(
    root: Path, baseline: dict, *, config: dict | None = None,
) -> list[str]:
    cfg = config if config is not None else _load_project_config(root)
    current: dict[str, str] = {}
    for path in software_input_files(root, config=cfg):
        relative = path.relative_to(root).as_posix()
        current[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    before = {
        path: item.get("sha256") for path, item in baseline.items()
        if is_software_input(path, root=root, config=cfg)
    }
    return sorted(
        path for path in {*before, *current}
        if before.get(path) != current.get(path)
    )


def verify_receipts(
    root: Path, task_id: str, *, profile: str, changed_paths: list[str],
    config: dict | None = None,
) -> dict:
    cfg = config if config is not None else _load_project_config(root)
    fingerprint = verification_fingerprint(root, config=cfg)
    receipts = load_test_receipts(root, task_id)
    by_suite = {item.get("suite"): item for item in receipts}
    required = required_suites(profile, changed_paths, root=root, config=cfg)
    problems: list[dict] = []
    accepted: list[dict] = []
    current_head = git_head(root)
    runner = root / "scripts/run_tests.py"
    current_runner = hashlib.sha256(runner.read_bytes()).hexdigest() if runner.is_file() else None
    for suite in required:
        item = by_suite.get(suite)
        reason = None
        if item is None:
            reason = "missing"
        elif item.get("task_id") != task_id:
            reason = "wrong-task"
        elif item.get("result") != "passed":
            reason = "failed"
        elif item.get("fingerprint") != fingerprint:
            reason = "stale"
        elif item.get("head") != current_head:
            reason = "head-changed"
        elif item.get("runner_hash") != current_runner:
            reason = "runner-changed"
        if reason:
            problems.append({
                "suite": suite,
                "reason": reason,
                "command": _format_suite_command(suite, cfg),
            })
        else:
            accepted.append(receipt_summary(item))
    return {
        "profile": profile,
        "fingerprint": fingerprint,
        "required_suites": required,
        "receipts": [receipt_summary(item) for item in receipts],
        "accepted": accepted,
        "problems": problems,
        "status": "passed" if not problems else "blocked",
    }


def clear_test_receipts(root: Path, task_id: str) -> None:
    directory = receipt_directory(root, task_id)
    if not directory.is_dir():
        return
    for path in directory.glob("*.json"):
        path.unlink(missing_ok=True)
    try:
        directory.rmdir()
        directory.parent.rmdir()
    except OSError:
        pass


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def verification_identity(root: Path) -> dict:
    task = active_task(root)
    runner = root / "scripts/run_tests.py"
    return {"task_id": task["task_id"] if task else None, "head": git_head(root),
            "runner_hash": hashlib.sha256(runner.read_bytes()).hexdigest() if runner.is_file() else None,
            "fingerprint": verification_fingerprint(root)}
