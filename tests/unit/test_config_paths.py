from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from project_hooks.core.events import new_event
from project_hooks.infrastructure.config_paths import (
    LEGACY_CONFIG_PATH,
    LEGACY_INSTALLATION_PATH,
    PRIMARY_CONFIG_PATH,
    PRIMARY_INSTALLATION_PATH,
    has_project_config,
    read_project_config,
    resolve_config_path,
    resolve_config_relative,
    resolve_installation_path,
    resolve_installation_relative,
)
from project_hooks.infrastructure.persistence.store import append_events, rebuild
from project_hooks.infrastructure.system.project_manager import (
    LEAN_RESOURCE_DIRECTORIES,
    default_config,
    initialize_project,
    validate_project,
)
from project_hooks.infrastructure.system.verification import (
    SOFTWARE_INPUT_FILES,
    SOFTWARE_INPUT_PREFIXES,
    is_software_input,
    required_suites,
    verification_fingerprint,
    verification_input_rules,
    verify_receipts,
)
from project_hooks.ui.cli import commands
from project_hooks.ui.cli.entrypoint import detect_project_root
from project_hooks.ui.cli.errors import WorkflowError


class ConfigPathsTests(unittest.TestCase):
    def test_defaults_to_primary_when_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertFalse(has_project_config(root))
            self.assertEqual(resolve_config_relative(root), PRIMARY_CONFIG_PATH)
            self.assertEqual(resolve_config_path(root), root / PRIMARY_CONFIG_PATH)
            self.assertEqual(resolve_installation_relative(root), PRIMARY_INSTALLATION_PATH)
            self.assertEqual(resolve_installation_path(root), root / PRIMARY_INSTALLATION_PATH)

    def test_falls_back_to_legacy_codex_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy_cfg = root / LEGACY_CONFIG_PATH
            legacy_cfg.parent.mkdir(parents=True)
            legacy_cfg.write_text(json.dumps({"timezone": "UTC"}), encoding="utf-8")
            (root / LEGACY_INSTALLATION_PATH).write_text(json.dumps({"template_version": 19}), encoding="utf-8")

            self.assertTrue(has_project_config(root))
            self.assertEqual(resolve_config_relative(root), LEGACY_CONFIG_PATH)
            self.assertEqual(resolve_installation_relative(root), LEGACY_INSTALLATION_PATH)
            self.assertEqual(read_project_config(root), {"timezone": "UTC"})

    def test_primary_takes_precedence_when_both_exist(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / LEGACY_CONFIG_PATH).parent.mkdir(parents=True)
            (root / LEGACY_CONFIG_PATH).write_text('{"source":"legacy"}\n', encoding="utf-8")
            (root / PRIMARY_CONFIG_PATH).parent.mkdir(parents=True)
            (root / PRIMARY_CONFIG_PATH).write_text('{"source":"primary"}\n', encoding="utf-8")

            self.assertEqual(resolve_config_relative(root), PRIMARY_CONFIG_PATH)
            self.assertEqual(read_project_config(root), {"source": "primary"})

    def test_detect_project_root_resolves_linked_worktree_over_primary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            primary = Path(directory).resolve()
            (primary / PRIMARY_CONFIG_PATH).parent.mkdir(parents=True)
            (primary / PRIMARY_CONFIG_PATH).write_text("{}", encoding="utf-8")

            linked = primary / ".worktrees" / "exp-demo"
            (linked / PRIMARY_CONFIG_PATH).parent.mkdir(parents=True)
            (linked / PRIMARY_CONFIG_PATH).write_text("{}", encoding="utf-8")
            nested = linked / "program" / "sub"
            nested.mkdir(parents=True)

            self.assertEqual(detect_project_root(None, cwd=nested), linked)
            self.assertEqual(detect_project_root(primary, cwd=nested), primary)

            legacy_linked = primary / ".worktrees" / "legacy-demo"
            (legacy_linked / LEGACY_CONFIG_PATH).parent.mkdir(parents=True)
            (legacy_linked / LEGACY_CONFIG_PATH).write_text("{}", encoding="utf-8")
            self.assertEqual(detect_project_root(None, cwd=legacy_linked), legacy_linked)


class ConfigurableVerificationTests(unittest.TestCase):
    def _write_config(self, root: Path, data: dict) -> None:
        cfg = root / PRIMARY_CONFIG_PATH
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_empty_verification_commands_returns_no_required_suites(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_config(root, {"verification_commands": {}})
            self.assertEqual(required_suites("auto", ["program/app.py"], root=root), [])
            self.assertEqual(required_suites("release", ["program/app.py"], root=root), [])
            result = verify_receipts(root, "task-1", profile="auto", changed_paths=["program/app.py"])
            self.assertEqual(result["required_suites"], [])
            self.assertEqual(result["problems"], [])
            self.assertEqual(result["status"], "passed")

    def test_custom_verification_inputs_and_command_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_config(root, {
                "verification_commands": {
                    "unit": {"argv": ["pytest", "-q", "tests/unit"]},
                },
                "verification_inputs": {
                    "prefixes": ["program/", "src"],
                    "files": ["pyproject.toml"],
                },
            })
            (root / "program").mkdir()
            (root / "program" / "solver.py").write_text("print(1)\n", encoding="utf-8")
            self.assertTrue(is_software_input("program/solver.py", root=root))
            self.assertTrue(is_software_input("src/lib.py", root=root))
            self.assertTrue(is_software_input("pyproject.toml", root=root))
            self.assertFalse(is_software_input("project_hooks/x.py", root=root))
            result = verify_receipts(root, "task-1", profile="auto", changed_paths=["program/solver.py"])
            self.assertEqual(result["required_suites"], ["unit"])
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["problems"][0]["command"], "pytest -q tests/unit")

    def test_omitted_verification_inputs_preserves_legacy_defaults_and_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_config(root, {
                "verification_commands": {
                    "fast": {"argv": ["py", "-3.12", "scripts/run_tests.py", "fast"]},
                    "full": {"argv": ["py", "-3.12", "scripts/run_tests.py", "full"]},
                },
            })
            (root / "project_hooks").mkdir()
            sample = root / "project_hooks" / "mod.py"
            sample.write_bytes(b"VALUE = 42\n")
            (root / "program").mkdir()
            (root / "program" / "ignored.py").write_bytes(b"IGNORED = 1\n")

            prefixes, files = verification_input_rules(root)
            self.assertEqual(prefixes, SOFTWARE_INPUT_PREFIXES)
            self.assertEqual(files, set(SOFTWARE_INPUT_FILES))

            expected = hashlib.sha256()
            expected.update(b"project_hooks/mod.py\0")
            expected.update(hashlib.sha256(b"VALUE = 42\n").digest())
            self.assertEqual(verification_fingerprint(root), expected.hexdigest())


class LayeredCheckAndSlimDirsTests(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True, capture_output=True)
        initialize_project(root, "3.0.0", unified=False)

    def test_slim_preset_dirs_and_default_catalog_config(self) -> None:
        cfg = default_config()
        self.assertIn("catalog", cfg)
        self.assertIn("*_assets", cfg["catalog"]["ignore_dir_globs"])
        self.assertIn(".png", cfg["catalog"]["ignore_extensions"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self._init_repo(root)
            for rel in LEAN_RESOURCE_DIRECTORIES:
                self.assertTrue((root / rel).is_dir())
            for legacy in ("resources/source", "resources/data", "resources/theory", "resources/reports"):
                self.assertFalse((root / legacy).exists())
            validate_project(root)

    def test_check_warns_on_missing_catalog_and_hard_fails_on_external_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self._init_repo(root)
            journal = root / "maintenance/events.jsonl"
            state = root / ".project_hooks"
            db_path = state / "maintenance.sqlite3"
            missing_event = new_event(
                "catalog.item_upserted",
                branch="main",
                task_id=None,
                payload={
                    "item_id": "note-missing",
                    "kind": "other",
                    "title": "Old missing note",
                    "summary": "",
                    "path": "resources/notes/gone.md",
                    "status": "active",
                    "tags": [],
                    "source": "",
                    "metadata": {},
                    "created_at": "2026-12-20 10:00:00（Asia/Shanghai）",
                },
                timezone="Asia/Shanghai",
            )
            append_events(journal, state, [missing_event])
            rebuild(db_path, journal).close()
            (root / "resources/notes/new-doc.md").write_text("# unindexed\n", encoding="utf-8")
            assets = root / "resources/notes/doc_assets"
            assets.mkdir(parents=True, exist_ok=True)
            (assets / "fig.png").write_bytes(b"png")

            previous_root = commands.ROOT
            try:
                commands.set_project_root(root)
                with mock.patch.object(commands, "__version__", "3.0.0"):
                    report = commands.inspect_repository(raise_on_error=True)
                    self.assertEqual(report["status"], "passed")
                    self.assertEqual(report["errors"], [])
                    health = report["catalog_health"]
                    self.assertFalse(health["all_registered"])
                    self.assertEqual(health["registered_count"], 1)
                    self.assertEqual(health["missing_files"], ["resources/notes/gone.md"])
                    self.assertEqual(health["unregistered_files"], ["resources/notes/new-doc.md"])
                    self.assertEqual(health["acknowledged_missing_count"], 0)
                    self.assertTrue(report["warnings"])
                    self.assertFalse(any("fig.png" in w for w in report["warnings"]))
                    # pre-commit must not hard-fail on pre-existing missing/unindexed catalog warnings.
                    commands.pre_commit_check()

                    # Acknowledging the missing item suppresses its warning.
                    ack_event = new_event(
                        "catalog.item_upserted",
                        branch="main",
                        task_id=None,
                        payload={
                            "item_id": "note-missing",
                            "kind": "other",
                            "title": "Old missing note",
                            "summary": "",
                            "path": "resources/notes/gone.md",
                            "status": "active",
                            "tags": [],
                            "source": "",
                            "metadata": {"missing_acknowledged": True, "missing_ack_reason": "archived offline"},
                            "created_at": "2026-12-20 10:00:00（Asia/Shanghai）",
                        },
                        timezone="Asia/Shanghai",
                    )
                    append_events(journal, state, [ack_event])
                    rebuild(db_path, journal).close()
                    acked = commands.inspect_repository(raise_on_error=True)
                    self.assertEqual(acked["catalog_health"]["missing_files"], [])
                    self.assertEqual(acked["catalog_health"]["acknowledged_missing_count"], 1)

                    # Hard error (e.g. external resource root) must raise.
                    fake_summary = {
                        "issues": [],
                        "hard_issues": [{"code": "RESOURCE_ROOT_EXTERNAL", "message": "资料根目录指向项目外: resources", "hard": True}],
                        "warnings": [],
                        "registered_count": 1,
                        "unregistered_files": [],
                        "missing_files": [],
                        "acknowledged_missing_count": 1,
                        "all_registered": True,
                    }
                    with mock.patch.object(commands, "catalog_health_summary", return_value=fake_summary):
                        with self.assertRaises(WorkflowError):
                            commands.inspect_repository(raise_on_error=True)
            finally:
                commands.set_project_root(previous_root)


if __name__ == "__main__":
    unittest.main()
