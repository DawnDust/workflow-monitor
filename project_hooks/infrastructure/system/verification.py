"""Task-scoped test receipts and deterministic software-input fingerprints."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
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


def is_software_input(relative: str) -> bool:
    path = relative.replace("\\", "/").lstrip("./")
    return path in SOFTWARE_INPUT_FILES or path.startswith(SOFTWARE_INPUT_PREFIXES)


def software_input_files(root: Path) -> list[Path]:
    result: list[Path] = []
    for rel in SOFTWARE_INPUT_FILES:
        candidate = root / rel
        if candidate.is_file():
            result.append(candidate)
    ignored = EXCLUDED_PARTS | {".worktrees"}
    for prefix in SOFTWARE_INPUT_PREFIXES:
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
                if not path.is_symlink() and path.is_file() and is_software_input(path.relative_to(root).as_posix()):
                    result.append(path)
    return sorted(result, key=lambda item: item.relative_to(root).as_posix())


def verification_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for path in software_input_files(root):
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


def work_content_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for path in work_content_files(root):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8", errors="surrogateescape") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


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
        "runner_hash": hashlib.sha256(runner.read_bytes()).hexdigest(),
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


def required_suites(profile: str, changed_paths: list[str]) -> list[str]:
    if profile == "release":
        return ["fast", "release"]
    if any(is_software_input(path) for path in changed_paths):
        return ["fast", "full"]
    return []


def changed_paths_from_baseline(root: Path, baseline: dict) -> list[str]:
    current: dict[str, str] = {}
    for path in software_input_files(root):
        relative = path.relative_to(root).as_posix()
        current[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    before = {
        path: item.get("sha256") for path, item in baseline.items()
        if is_software_input(path)
    }
    return sorted(
        path for path in {*before, *current}
        if before.get(path) != current.get(path)
    )


def verify_receipts(
    root: Path, task_id: str, *, profile: str, changed_paths: list[str],
) -> dict:
    fingerprint = verification_fingerprint(root)
    receipts = load_test_receipts(root, task_id)
    by_suite = {item.get("suite"): item for item in receipts}
    required = required_suites(profile, changed_paths)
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
                "command": f"python scripts/run_tests.py {suite}",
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
            "runner_hash": hashlib.sha256(runner.read_bytes()).hexdigest(),
            "fingerprint": verification_fingerprint(root)}
