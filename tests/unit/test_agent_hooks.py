from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks.infrastructure.persistence.project_registry import ProjectRegistry
from project_hooks.infrastructure.system.agent_hooks import handle_hook_payload, handle_stdin
from project_hooks.infrastructure.system.project_manager import (
    PLUGIN_PRE_TOOL_GUARD_PS1,
    PLUGIN_SESSION_START_PS1,
)


class AgentHooksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project"
        self.root.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_session_start_injects_context_for_camel_snake_and_fallback_root(self) -> None:
        for payload in (
            {"hookEventName": "SessionStart", "cwd": str(self.root)},
            {"hook_event_name": "SessionStart", "workspace_paths": [str(self.root)]},
            {"hook_event_name": "SessionStart", "workspacePaths": [str(self.root)]},
        ):
            result = handle_hook_payload(
                payload,
                project_finder=lambda path: self.root if path == self.root else None,
                context_loader=lambda _path: "# 工作上下文\n- 分支：main\n",
            )
            self.assertEqual(
                result,
                {"injectSteps": [{"systemMessage": {"systemMessage": "# 工作上下文\n- 分支：main"}}]},
                payload,
            )

        # --project fallback works even when payload omits cwd/workspacePaths.
        fallback_result = handle_stdin(
            project_finder=lambda path: self.root if path == self.root else None,
            context_loader=lambda _path: "# 工作上下文\n- 分支：main\n",
            fallback_root=self.root,
            stream=io.StringIO(json.dumps({"hook_event_name": "SessionStart"})),
        )
        self.assertEqual(
            fallback_result,
            {"injectSteps": [{"systemMessage": {"systemMessage": "# 工作上下文\n- 分支：main"}}]},
        )

        outside = handle_hook_payload(
            {"hookEventName": "SessionStart", "cwd": str(self.root / "elsewhere")},
            project_finder=lambda _path: None,
            context_loader=lambda _path: "ignored",
        )
        self.assertEqual(outside, {})

        broken = handle_hook_payload(
            {"hookEventName": "SessionStart", "cwd": str(self.root)},
            project_finder=lambda _path: self.root,
            context_loader=lambda _path: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        self.assertEqual(broken, {})

        # PreToolUse is handled directly by pre-tool-guard.ps1, not Python agent-hook.
        self.assertEqual(
            handle_hook_payload(
                {"hookEventName": "PreToolUse", "cwd": str(self.root)},
                project_finder=lambda _path: self.root,
                context_loader=lambda _path: "ignored",
            ),
            {},
        )

    @unittest.skipUnless(os.name == "nt", "PowerShell guard script test requires Windows")
    def test_powershell_session_start_script_handles_snake_case_cache(self) -> None:
        self.assertTrue(PLUGIN_SESSION_START_PS1.isascii())
        config_dir = self.root / ".workflow-monitor"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "workflow.json").write_text('{"version": 3}\n', encoding="utf-8")
        cache_dir = self.root / ".project_hooks"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "session-brief.md").write_text("# 工作上下文\n- 分支：main\n", encoding="utf-8", newline="\n")
        ps1 = self.root / "session-start.ps1"
        ps1.write_text(PLUGIN_SESSION_START_PS1, encoding="ascii")

        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps1),
            ],
            input=json.dumps({"hook_event_name": "SessionStart", "workspace_paths": [str(self.root)]}),
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        data = json.loads(completed.stdout.strip())
        self.assertEqual(
            data,
            {"injectSteps": [{"systemMessage": {"systemMessage": "# 工作上下文\n- 分支：main"}}]},
        )

    def test_plugin_hook_scripts_stay_synced_with_templates(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        hooks_dir = repo_root / ".agents" / "plugins" / "workflow-monitor" / "hooks"
        self.assertTrue(PLUGIN_SESSION_START_PS1.isascii())
        self.assertTrue(PLUGIN_PRE_TOOL_GUARD_PS1.isascii())
        self.assertEqual(
            (hooks_dir / "session-start.ps1").read_bytes(),
            PLUGIN_SESSION_START_PS1.encode("utf-8"),
        )
        self.assertEqual(
            (hooks_dir / "pre-tool-guard.ps1").read_bytes(),
            PLUGIN_PRE_TOOL_GUARD_PS1.encode("utf-8"),
        )

    @unittest.skipUnless(os.name == "nt", "PowerShell guard script test requires Windows")
    def test_powershell_session_start_script_cache_freshness_and_fallback(self) -> None:
        self.assertTrue(PLUGIN_SESSION_START_PS1.isascii())
        config_dir = self.root / ".workflow-monitor"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "workflow.json").write_text('{"version": 3}\n', encoding="utf-8")
        cache_dir = self.root / ".project_hooks"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / "session-brief.md"
        cache_file.write_text("# cached\n", encoding="utf-8", newline="\n")
        ps1 = self.root / "session-start.ps1"
        ps1.write_text(PLUGIN_SESSION_START_PS1, encoding="ascii")

        def run_session_start(project_root: Path) -> dict:
            completed = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                ],
                input=json.dumps({"hook_event_name": "SessionStart", "workspace_paths": [str(project_root)]}),
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return json.loads(completed.stdout.strip())

        def compile_stub_exe(target: Path, marker_text: str) -> None:
            cs_source = (
                "using System;\n"
                "public static class Stub {\n"
                "  public static int Main(string[] args) {\n"
                f"    Console.WriteLine({json.dumps(json.dumps({'injectSteps': [{'systemMessage': {'systemMessage': marker_text}}]}))});\n"
                "    return 0;\n"
                "  }\n"
                "}\n"
            )
            compile_cmd = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"Add-Type -TypeDefinition @'\n{cs_source}'@ -OutputType ConsoleApplication -OutputAssembly '{target}'",
            ]
            completed = subprocess.run(compile_cmd, text=True, capture_output=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)

        def set_mtime(path: Path, ts: float) -> None:
            os.utime(path, (ts, ts))

        stub_exe = self.root / "workflow-monitor.exe"
        compile_stub_exe(stub_exe, "# fresh-from-exe")

        # Prepare normal .git dir, events.jsonl, and active-task.json older than cache.
        base_ts = 1_700_000_000.0
        git_dir = self.root / ".git"
        git_dir.mkdir()
        git_head = git_dir / "HEAD"
        git_head.write_text("ref: refs/heads/main\n", encoding="utf-8")
        events_file = self.root / "maintenance" / "events.jsonl"
        events_file.parent.mkdir(parents=True, exist_ok=True)
        events_file.write_text("{}\n", encoding="utf-8")
        active_task = cache_dir / "active-task.json"
        active_task.write_text("{}\n", encoding="utf-8")

        for p in (git_head, events_file, active_task):
            set_mtime(p, base_ts)
        set_mtime(cache_file, base_ts + 10)

        # Fresh cache must be returned without invoking workflow-monitor.exe.
        self.assertEqual(
            run_session_start(self.root),
            {"injectSteps": [{"systemMessage": {"systemMessage": "# cached"}}]},
        )

        # Each source being newer than session-brief.md invalidates the cache.
        for label, source in (
            ("active-task.json", active_task),
            ("events.jsonl", events_file),
            (".git/HEAD", git_head),
        ):
            set_mtime(source, base_ts + 20)
            self.assertEqual(
                run_session_start(self.root),
                {"injectSteps": [{"systemMessage": {"systemMessage": "# fresh-from-exe"}}]},
                label,
            )
            set_mtime(source, base_ts)

        # Broken executable falls back gracefully to cached text.
        stub_exe.write_bytes(b"not-a-valid-exe")
        set_mtime(active_task, base_ts + 20)
        self.assertEqual(
            run_session_start(self.root),
            {"injectSteps": [{"systemMessage": {"systemMessage": "# cached"}}]},
        )

        # Missing executable also falls back gracefully to cached text.
        stub_exe.unlink()
        self.assertEqual(
            run_session_start(self.root),
            {"injectSteps": [{"systemMessage": {"systemMessage": "# cached"}}]},
        )

        # Linked worktree .git file with gitdir: <path> pointing to newer HEAD invalidates cache.
        wt_root = self.root / ".worktrees" / "exp-1"
        (wt_root / ".workflow-monitor").mkdir(parents=True)
        (wt_root / ".workflow-monitor" / "workflow.json").write_text('{"version": 3}\n', encoding="utf-8")
        wt_cache_dir = wt_root / ".project_hooks"
        wt_cache_dir.mkdir(parents=True)
        wt_cache_file = wt_cache_dir / "session-brief.md"
        wt_cache_file.write_text("# wt-cached\n", encoding="utf-8", newline="\n")
        wt_git_dir = git_dir / "worktrees" / "exp-1"
        wt_git_dir.mkdir(parents=True)
        wt_head = wt_git_dir / "HEAD"
        wt_head.write_text("ref: refs/heads/experiment/exp-1\n", encoding="utf-8")
        (wt_root / ".git").write_text(f"gitdir: {wt_git_dir.as_posix()}\n", encoding="utf-8")
        compile_stub_exe(stub_exe, "# wt-fresh-from-exe")

        set_mtime(wt_head, base_ts)
        set_mtime(wt_cache_file, base_ts + 10)
        self.assertEqual(
            run_session_start(wt_root),
            {"injectSteps": [{"systemMessage": {"systemMessage": "# wt-cached"}}]},
        )
        set_mtime(wt_head, base_ts + 20)
        self.assertEqual(
            run_session_start(wt_root),
            {"injectSteps": [{"systemMessage": {"systemMessage": "# wt-fresh-from-exe"}}]},
        )

    @unittest.skipUnless(os.name == "nt", "PowerShell guard script test requires Windows")
    def test_powershell_pre_tool_guard_script_matches_contract(self) -> None:
        self.assertTrue(PLUGIN_PRE_TOOL_GUARD_PS1.isascii())
        config_dir = self.root / ".workflow-monitor"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "workflow.json").write_text('{"version": 3}\n', encoding="utf-8")
        ps1 = self.root / "pre-tool-guard.ps1"
        ps1.write_text(PLUGIN_PRE_TOOL_GUARD_PS1, encoding="ascii")

        def run_ps1(raw_input: str) -> dict:
            completed = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                ],
                input=raw_input,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return json.loads(completed.stdout.strip())

        for protected in (
            "maintenance/events.jsonl",
            ".project_hooks/maintenance.sqlite3",
            ".project_hooks/active-task.json",
            ".git/workflow-monitor/registry.sqlite3",
            ".worktrees/exp/maintenance/events.jsonl",
            ".worktrees/exp/.project_hooks/active-task.json",
        ):
            decision = run_ps1(json.dumps({
                "hookEventName": "PreToolUse",
                "cwd": str(self.root),
                "toolCall": {"name": "write_file", "args": {"Path": str(self.root / protected)}},
            }))
            self.assertEqual(decision["decision"], "deny", protected)
            self.assertIn("禁止直接修改", decision["reason"])

        # snake_case payload aliases (hook_event_name, workspace_paths, tool_call)
        snake_protected = run_ps1(json.dumps({
            "hook_event_name": "PreToolUse",
            "workspace_paths": [str(self.root)],
            "tool_call": {"name": "edit_file", "args": {"Path": str(self.root / "maintenance/events.jsonl")}},
        }))
        self.assertEqual(snake_protected["decision"], "deny")

        safe_file = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "edit_file", "args": {"Path": str(self.root / "program/run.py")}},
        }))
        self.assertEqual(safe_file, {"decision": "allow"})

        outside_file = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "write_file", "args": {"Path": str(Path(self.temp.name) / "artifacts/plan.md")}},
        }))
        self.assertEqual(outside_file, {"decision": "ask"})

        destructive_cmd = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "Remove-Item .project_hooks/active-task.json"}},
        }))
        self.assertEqual(destructive_cmd["decision"], "deny")
        self.assertIn("禁止通过终端命令", destructive_cmd["reason"])

        for risky in (
            "git push origin main",
            "git merge experiment/x",
            "gh pr merge 12",
            ".\\workflow-monitor.exe task abandon --reason test",
            ".\\workflow-monitor.exe db rebuild",
        ):
            decision = run_ps1(json.dumps({
                "hookEventName": "PreToolUse",
                "cwd": str(self.root),
                "toolCall": {"name": "run_command", "args": {"CommandLine": risky}},
            }))
            self.assertEqual(decision["decision"], "force_ask", risky)
            self.assertIn("必须获得用户明确确认", decision["reason"])

        normal_cmd = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
        }))
        self.assertEqual(normal_cmd, {"decision": "ask"})

        for safe_wm in (
            ".\\workflow-monitor.exe status",
            "workflow-monitor.exe start --track stable --scope \"fix bug\" --compact",
            ".\\workflow-monitor.exe report --verify fast --compact",
            ".\\workflow-monitor.exe end --compact",
            ".\\workflow-monitor.exe check",
            ".\\workflow-monitor.exe catalog folder index",
            f'"{self.root / "workflow-monitor.exe"}" status',
        ):
            decision = run_ps1(json.dumps({
                "hookEventName": "PreToolUse",
                "cwd": str(self.root),
                "toolCall": {"name": "run_command", "args": {"CommandLine": safe_wm}},
            }))
            self.assertEqual(decision, {"decision": "allow"}, safe_wm)

        for non_allow_wm in (
            ".\\workflow-monitor.exe update --from-exe other.exe",
            ".\\workflow-monitor.exe install",
            ".\\workflow-monitor.exe --project . uninstall",
            ".\\workflow-monitor.exe status && git status",
            ".\\workflow-monitor.exe status | Out-File out.txt",
            ".\\workflow-monitor.exe status > out.txt",
        ):
            decision = run_ps1(json.dumps({
                "hookEventName": "PreToolUse",
                "cwd": str(self.root),
                "toolCall": {"name": "run_command", "args": {"CommandLine": non_allow_wm}},
            }))
            self.assertEqual(decision, {"decision": "ask"}, non_allow_wm)

        chained_wm_risky = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": ".\\workflow-monitor.exe status && .\\workflow-monitor.exe db rebuild"}},
        }))
        self.assertEqual(chained_wm_risky["decision"], "force_ask")

        chained_wm_destructive = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": ".\\workflow-monitor.exe status; Remove-Item .project_hooks/active-task.json"}},
        }))
        self.assertEqual(chained_wm_destructive["decision"], "deny")

        evil_prefix_destructive = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "workflow-monitor.exe-evil rm maintenance/events.jsonl"}},
        }))
        self.assertEqual(evil_prefix_destructive["decision"], "deny")

        sqlite_suffix_ps1 = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "py -3.12 -c \"print('.project_hooks/maintenance.sqlite3')\""}},
        }))
        self.assertEqual(sqlite_suffix_ps1, {"decision": "ask"})

        sqlite_cli_ps1 = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "sqlite3 .project_hooks/maintenance.sqlite3 \"DELETE FROM events;\""}},
        }))
        self.assertEqual(sqlite_cli_ps1["decision"], "deny")

        # False positive 1: stderr redirect or non-protected output should not trigger deny.
        redir_ok = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "py -3.12 -c \"print('maintenance/events.jsonl')\" > tmp.log 2>&1"}},
        }))
        self.assertEqual(redir_ok, {"decision": "ask"})

        # False positive 2: git merge-base should not match git merge.
        merge_base_ok = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git merge-base main HEAD"}},
        }))
        self.assertEqual(merge_base_ok, {"decision": "ask"})

        # Bypass 1: multi-segment command mentioning workflow-monitor.exe before destructive op.
        chained_bypass = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(self.root),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "echo workflow-monitor.exe && Remove-Item .project_hooks/active-task.json"}},
        }))
        self.assertEqual(chained_bypass["decision"], "deny")

        # Bypass 2: linked worktree targeting primary repo protected file.
        wt_root = self.root / ".worktrees" / "exp-1"
        (wt_root / ".workflow-monitor").mkdir(parents=True)
        (wt_root / ".workflow-monitor" / "workflow.json").write_text('{"version": 3}\n', encoding="utf-8")
        wt_to_main = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(wt_root),
            "toolCall": {"name": "edit_file", "args": {"Path": str(self.root / "maintenance/events.jsonl")}},
        }))
        self.assertEqual(wt_to_main["decision"], "deny")

        outside_project = run_ps1(json.dumps({
            "hookEventName": "PreToolUse",
            "cwd": str(Path(self.temp.name)),
            "toolCall": {"name": "write_file", "args": {"Path": str(self.root / "maintenance/events.jsonl")}},
        }))
        self.assertEqual(outside_project, {"decision": "ask"})

        self.assertEqual(run_ps1("{not-json"), {"decision": "ask"})

    def test_handle_stdin_returns_empty_json_on_invalid_input(self) -> None:
        self.assertEqual(
            handle_stdin(
                project_finder=lambda _p: self.root,
                context_loader=lambda _p: "",
                stream=io.StringIO("{not-json"),
            ),
            {},
        )

    def test_project_registry_read_uses_readonly_and_immutable_fallback(self) -> None:
        db_path = self.root / "registry.sqlite3"
        registry = ProjectRegistry.create(db_path)
        registry.configure(enabled=True, unified=True)
        self.assertTrue(registry.enabled)

        real_connect = sqlite3.connect
        seen_uris: list[str] = []

        def fake_connect(target, *args, **kwargs):
            target_text = str(target)
            seen_uris.append(target_text)
            if "mode=ro" in target_text and "immutable=1" not in target_text:
                raise sqlite3.OperationalError("unable to open database file")
            return real_connect(target, *args, **kwargs)

        with patch("project_hooks.infrastructure.persistence.project_registry.sqlite3.connect", side_effect=fake_connect):
            self.assertTrue(registry.enabled)
            self.assertTrue(registry.setting("unified"))

        self.assertTrue(any("mode=ro" in uri for uri in seen_uris))
        self.assertTrue(any("immutable=1" in uri for uri in seen_uris))


if __name__ == "__main__":
    unittest.main()
