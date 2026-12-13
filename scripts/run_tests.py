"""Layered, parallel test runner for project-hooks maintainers."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from project_hooks.infrastructure.config_paths import has_project_config
from project_hooks.infrastructure.system.verification import iso_now, write_test_receipt, verification_identity
MODULES = (
    "tests.unit.test_resource_gate",
    "tests.unit.test_folder_index",
    "tests.unit.test_project_templates",
    "tests.unit.test_privacy",
    "tests.unit.test_transaction",
    "tests.unit.test_reviews",
    "tests.integration.persistence.test_reviews",
    "tests.unit.test_automation",
    "tests.integration.persistence.test_reporting",
    "tests.unit.test_agent_output",
    "tests.integration.system.test_diagnostics",
    "tests.unit.application.test_action_service",
    "tests.integration.persistence.test_workflow",
    "tests.integration.persistence.test_multi_worktree",
    "tests.distribution.test_distribution",
    "tests.distribution.test_public_release",
    "tests.integration.web.test_dashboard",
    "tests.unit.test_architecture",
    "tests.unit.test_research_attention",
    "tests.unit.test_config_paths",
    "tests.unit.test_agent_hooks",
    "tests.unit.test_cli_read_only",
    "tests.unit.test_worktree_cleanup",
    "tests.unit.test_runtime_delegation",
)
FAST_CLASSES = (
    "tests.unit.test_resource_gate.ResourceGateTests",
    "tests.unit.test_folder_index.FolderIndexTests",
    "tests.unit.test_project_templates.ProjectTemplateTests",
    "tests.unit.test_privacy.PrivacyTests",
    "tests.unit.test_transaction.MutationLockTests",
    "tests.unit.test_reviews.ReviewTests",
    "tests.unit.test_automation.AutomationTests",
    "tests.unit.test_agent_output.AgentOutputTests",
    "tests.integration.system.test_diagnostics.DiagnosticsTests",
    "tests.unit.application.test_action_service.WorkflowActionTests",
    "tests.integration.web.test_dashboard.WebProjectionTests",
    "tests.integration.web.test_dashboard.WebDashboardBridgeTests",
    "tests.integration.web.test_dashboard.WebDashboardIntegrationTests",
    "tests.unit.test_architecture.ArchitectureTests",
    "tests.unit.test_config_paths.ConfigPathsTests",
    "tests.unit.test_agent_hooks.AgentHooksTests",
    "tests.unit.test_cli_read_only.CliReadOnlyTests",
    "tests.unit.test_worktree_cleanup.WorktreeCleanupClassifierTests",
    "tests.unit.test_runtime_delegation.RuntimeDelegationTests",
)
CORE_SMOKE = (
    "tests.integration.persistence.test_multi_worktree.MultiWorktreeTests.test_three_real_worktrees_parallel_and_project_progress",
    "tests.integration.persistence.test_multi_worktree.MultiWorktreeTests.test_outbox_survives_failure_and_retries_without_duplicates",
    "tests.integration.persistence.test_workflow.ProjectHooksSqliteTests.test_install_rebuilds_database_and_context_is_available",
    "tests.integration.persistence.test_workflow.ProjectHooksSqliteTests.test_record_events_preserves_journal_when_projection_fails",
    "tests.integration.persistence.test_workflow.ProjectHooksSqliteTests.test_failed_exploration_start_restores_branch_active_state_and_journal",
    "tests.integration.persistence.test_workflow.ProjectHooksSqliteTests.test_end_can_update_final_state_in_one_step_with_auto_commit",
    "tests.integration.persistence.test_workflow.ProjectHooksSqliteTests.test_catalog_cli_scan_relations_context_and_rebuild",
)
DISTRIBUTION_CLASS = "tests.distribution.test_distribution.DistributionTests"
PUBLIC_RELEASE_CLASS = "tests.distribution.test_public_release.PublicReleaseSurfaceTests"
# The first measured branch baseline is 46%. CLI integration tests execute copied
# project modules in child processes, so this conservative floor guards regressions
# without pretending those child paths are uncovered product behavior.
COVERAGE_FLOOR = 51


def flatten(suite: unittest.TestSuite) -> list[str]:
    result: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            result.extend(flatten(item))
        else:
            result.append(item.id())
    return result


def load_ids(names: tuple[str, ...] | list[str]) -> list[str]:
    return flatten(unittest.defaultTestLoader.loadTestsFromNames(list(names)))


def changed_files() -> set[str]:
    completed = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, text=True,
        encoding="utf-8", errors="replace", capture_output=True, check=False,
    )
    return {line[3:].replace("\\", "/") for line in completed.stdout.splitlines() if len(line) > 3}


def fast_ids() -> list[str]:
    changed = changed_files()
    names: list[str] = list(FAST_CLASSES)
    core_changed = any(
        path.startswith(("project_hooks/", "tests/")) or path in {"AGENTS.md", "maintenance/README.md"}
        for path in changed
    )
    distribution_changed = any(
        path.startswith(("scripts/", ".github/"))
        or path in {
            "project_hooks/infrastructure/config_paths.py",
            "project_hooks/infrastructure/system/agent_hooks.py",
            "project_hooks/infrastructure/system/project_manager.py",
            "project_hooks/infrastructure/system/updater.py",
            "project_hooks/ui/windows/main.py",
            "project_hooks/windows_entry.py",
        }
        for path in changed
    )
    if core_changed or not changed:
        names.extend(CORE_SMOKE)
    if distribution_changed or any(path.startswith("tests/") for path in changed):
        names.append(DISTRIBUTION_CLASS)
        names.append(PUBLIC_RELEASE_CLASS)
    ids = load_ids(names)
    return list(dict.fromkeys(ids))


def _is_heavy_test(test_id: str) -> bool:
    return test_id.startswith(("tests.integration.persistence.", "tests.distribution."))


def chunks(items: list[str], count: int) -> list[list[str]]:
    if not items:
        return []
    groups: dict[str, list[str]] = {}
    for item in items:
        cls = item.rsplit(".", 1)[0]
        groups.setdefault(cls, []).append(item)
    worker_count = max(1, min(count, len(items)))
    heavy_slices: list[list[str]] = []
    light_classes: list[list[str]] = []
    max_heavy_group = 6
    for cls_items in groups.values():
        if _is_heavy_test(cls_items[0]) and worker_count > 1:
            for start in range(0, len(cls_items), max_heavy_group):
                heavy_slices.append(cls_items[start:start + max_heavy_group])
        else:
            light_classes.append(cls_items)
    light_buckets: list[list[str]] = [[] for _ in range(min(worker_count, len(light_classes)))]
    light_classes.sort(key=len, reverse=True)
    for part in light_classes:
        target = min(light_buckets, key=len)
        target.extend(part)
    heavy_slices.sort(key=len, reverse=True)
    return [*heavy_slices, *(bucket for bucket in light_buckets if bucket)]


def run_chunk(test_ids: list[str], coverage: bool) -> tuple[int, float, str]:
    command = [sys.executable]
    if coverage:
        command += ["-m", "coverage", "run", "--branch", "--parallel-mode", "--source=project_hooks"]
    command += ["-m", "unittest", *test_ids]
    started = time.perf_counter()
    completed = subprocess.run(
        command, cwd=ROOT, text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
    )
    return completed.returncode, time.perf_counter() - started, completed.stdout


def clean_coverage_data() -> None:
    candidates = [ROOT / ".coverage", *ROOT.glob(".coverage.*")]
    for path in candidates:
        if path.is_file():
            path.unlink()


def run_parallel(test_ids: list[str], *, jobs: int, coverage: bool) -> tuple[int, int, float | None]:
    if coverage:
        clean_coverage_data()
    started = time.perf_counter()
    groups = chunks(test_ids, jobs)
    worker_count = max(1, min(jobs, len(groups)))
    failures: list[tuple[int, float, str]] = []
    timings: list[float] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [executor.submit(run_chunk, group, coverage) for group in groups]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            timings.append(result[1])
            if result[0] != 0:
                failures.append(result)
    elapsed = time.perf_counter() - started
    for _, duration, output in failures:
        print(f"\n--- failed worker ({duration:.2f}s) ---\n{output}", file=sys.stderr)
    print(json.dumps({
        "tests": len(test_ids), "workers": worker_count, "chunks": len(groups),
        "seconds": round(elapsed, 3),
        "slowest_worker_seconds": round(max(timings, default=0), 3), "failures": len(failures),
    }, ensure_ascii=False))
    if failures:
        return 1, len(failures), None
    if coverage:
        combine = subprocess.run([sys.executable, "-m", "coverage", "combine"], cwd=ROOT, check=False)
        if combine.returncode:
            return combine.returncode, 1, None
        report = subprocess.run(
            [sys.executable, "-m", "coverage", "report", "--show-missing", f"--fail-under={COVERAGE_FLOOR}"],
            cwd=ROOT, check=False,
        )
        if report.returncode:
            return report.returncode, 1, None
        coverage_json = ROOT / ".project_hooks/test-coverage.json"
        coverage_json.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [sys.executable, "-m", "coverage", "json", "-o", str(coverage_json)],
            cwd=ROOT, check=False, stdout=subprocess.DEVNULL,
        )
        try:
            percent = float(json.loads(coverage_json.read_text(encoding="utf-8"))["totals"]["percent_covered"])
        except (OSError, ValueError, KeyError, TypeError):
            percent = None
        coverage_json.unlink(missing_ok=True)
    else:
        percent = None
    return 0, 0, percent


def validate_release_tag(application_version: str, tag: str | None = None) -> None:
    tag = os.environ.get("GITHUB_REF_NAME", "") if tag is None else tag
    if tag.startswith("v") and tag[1:] != application_version:
        raise RuntimeError(f"release tag/version mismatch: tag={tag}, application={application_version}")
    if tag.startswith("v"):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        if f"## {application_version}" not in changelog:
            raise RuntimeError(f"release version missing from CHANGELOG: {application_version}")


def descendant_process_ids(process_id: int) -> set[int]:
    """Return a process and all descendants using the Windows process snapshot."""
    if os.name != "nt":
        return {process_id}
    import ctypes
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    parent_by_pid: dict[int, int] = {}
    entry = ProcessEntry()
    entry.dwSize = ctypes.sizeof(ProcessEntry)
    if snapshot not in (0, -1) and kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
        while True:
            parent_by_pid[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        kernel32.CloseHandle(snapshot)
    process_ids = {process_id}
    changed = True
    while changed:
        changed = False
        for child, parent in parent_by_pid.items():
            if parent in process_ids and child not in process_ids:
                process_ids.add(child)
                changed = True
    return process_ids


def visible_window_title(process_id: int) -> str | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    process_ids = descendant_process_ids(process_id)

    titles: list[str] = []
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(window, _parameter):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value in process_ids and user32.IsWindowVisible(window):
            length = user32.GetWindowTextLengthW(window)
            if length:
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(window, buffer, length + 1)
                titles.append(buffer.value)
        return True

    user32.EnumWindows(collect, 0)
    return next((title for title in titles if title), None)


def wait_for_frozen_child(process: subprocess.Popen, timeout: float = 10.0) -> bool:
    """Exclude unavoidable one-file extraction from the application UI gate."""
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        if len(descendant_process_ids(process.pid)) > 1:
            return True
        time.sleep(0.05)
    return False


def wait_for_dashboard_window(process: subprocess.Popen, timeout: float) -> tuple[str | None, float]:
    started = time.monotonic()
    deadline = started + timeout
    title = None
    while process.poll() is None and time.monotonic() < deadline:
        title = visible_window_title(process.pid)
        if title:
            break
        time.sleep(0.05)
    return title, time.monotonic() - started


def stop_smoke_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def release_smoke() -> int:
    from project_hooks import __version__
    validate_release_tag(__version__)
    subprocess.run(
        [sys.executable, "scripts/build_windows_exe.py", "--channel", "stable"],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [sys.executable, "scripts/build_release.py", "--version", __version__], cwd=ROOT, check=True,
    )
    executable = ROOT / "dist" / "workflow-monitor.exe"
    version_process = subprocess.run(
        [str(executable), "version"], cwd=ROOT, check=True, capture_output=True,
    )
    version_text = version_process.stdout.decode("utf-8", "strict")
    version_data = json.loads(version_text)
    if version_data["application_version"] != __version__ or not version_data["build_identity"].get("build_id"):
        raise RuntimeError("frozen version/build identity smoke failed")
    if version_data.get("build_channel") != "stable":
        raise RuntimeError("release smoke did not produce a stable-channel executable")
    manifest = json.loads((ROOT / "dist/release-manifest.json").read_text(encoding="utf-8"))
    if manifest["build_identity"].get("build_id") != version_data["build_identity"].get("build_id"):
        raise RuntimeError("release manifest build identity does not match executable")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        portable = Path(directory)
        copied = portable / "workflow-monitor.exe"
        shutil.copy2(executable, copied)
        process = subprocess.Popen(
            [str(copied)], cwd=portable, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 20
        while not has_project_config(portable) and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        if not has_project_config(portable):
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            stdout, stderr = process.communicate(timeout=5)
            raise RuntimeError(
                "frozen empty-folder bootstrap failed: "
                + (stderr or stdout).decode("utf-8", "replace")
            )
        if os.name == "nt":
            title, _elapsed = wait_for_dashboard_window(process, 3.0)
            if title != "Workflow Monitor":
                raise RuntimeError("frozen no-argument startup did not expose a Dashboard window within 3 seconds")
        if process.poll() is None:
            stop_smoke_process(process)
        subprocess.run([str(copied), "check"], cwd=portable, check=True, capture_output=True)
        chinese = subprocess.run(
            [str(copied), "context", "--format", "markdown"], cwd=portable,
            check=True, capture_output=True,
        ).stdout.decode("utf-8", "strict")
        if "项目" not in chinese:
            raise RuntimeError("frozen UTF-8 Chinese output smoke failed")
        if os.name == "nt":
            bridge_marker = portable / ".bridge-ready"
            web_env = os.environ.copy()
            web_env["WORKFLOW_MONITOR_BRIDGE_READY_FILE"] = str(bridge_marker)
            web_dashboard = subprocess.Popen(
                [str(copied)],
                cwd=portable, env=web_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            if not wait_for_frozen_child(web_dashboard):
                stop_smoke_process(web_dashboard)
                raise RuntimeError("frozen Web Dashboard application process did not start")
            title, elapsed = wait_for_dashboard_window(web_dashboard, 3.0)
            if title != "Workflow Monitor":
                stop_smoke_process(web_dashboard)
                raise RuntimeError(
                    f"frozen Web Dashboard loading shell had no visible window after {elapsed:.2f}s"
                )
            deadline = time.monotonic() + 15
            while not bridge_marker.is_file() and web_dashboard.poll() is None and time.monotonic() < deadline:
                time.sleep(.1)
            if not bridge_marker.is_file():
                stdout, stderr = web_dashboard.communicate(timeout=5) if web_dashboard.poll() is not None else (b"", b"")
                stop_smoke_process(web_dashboard)
                raise RuntimeError(
                    "frozen Web Dashboard did not emit bridge-ready signal: "
                    + (stderr or stdout).decode("utf-8", "replace")
                )
            stop_smoke_process(web_dashboard)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", choices=("list", "fast", "full", "release"))
    parser.add_argument("--jobs", type=int, default=min(6, os.cpu_count() or 1))
    args = parser.parse_args(argv)
    all_ids = load_ids(MODULES)
    if args.suite == "list":
        print("\n".join(all_ids))
        print(f"\n{len(all_ids)} scenarios")
        return 0
    selected = fast_ids() if args.suite == "fast" else all_ids
    started_at = iso_now()
    identity = verification_identity(ROOT)
    code, failures, coverage = run_parallel(
        selected, jobs=max(1, args.jobs), coverage=args.suite in {"full", "release"},
    )
    if not code and args.suite == "release":
        try:
            code = release_smoke()
        except Exception as exc:
            print(f"release smoke failed: {exc}", file=sys.stderr)
            code = 1
        failures = int(bool(code))
    receipt = write_test_receipt(
        ROOT, suite=args.suite, result="passed" if code == 0 else "failed",
        tests=len(selected), failures=failures, coverage=coverage,
        started_at=started_at, finished_at=iso_now(), started_identity=identity,
    )
    return code or (1 if receipt and receipt["result"] != "passed" else 0)


if __name__ == "__main__":
    raise SystemExit(main())
