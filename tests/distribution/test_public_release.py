from __future__ import annotations

import re
import struct
import subprocess
import unittest
from pathlib import Path

import yaml
from project_hooks import __version__


ROOT = Path(__file__).resolve().parents[2]


class PublicReleaseSurfaceTests(unittest.TestCase):
    def test_every_test_module_is_registered_by_the_project_runner(self) -> None:
        from scripts.run_tests import MODULES

        discovered = {
            path.relative_to(ROOT).with_suffix("").as_posix().replace("/", ".")
            for path in (ROOT / "tests").rglob("test*.py")
        }
        self.assertEqual(discovered, set(MODULES))

    def test_public_governance_files_and_readmes_exist(self) -> None:
        for name in (
            "README.md",
            "README.zh-CN.md",
            "LICENSE",
            "CONTRIBUTING.md",
            "CODE_OF_CONDUCT.md",
            "SECURITY.md",
            "SUPPORT.md",
            "mkdocs.yml",
            "requirements-docs.txt",
        ):
            self.assertTrue((ROOT / name).is_file(), name)
        license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("DawnDust and contributors", license_text)

    def test_readmes_are_concise_bilingual_landing_pages(self) -> None:
        english = (ROOT / "README.md").read_text(encoding="utf-8")
        chinese = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertLess(len(english.splitlines()), 100)
        self.assertLess(len(chinese.splitlines()), 100)
        for text in (english, chinese):
            self.assertIn("DawnDust/workflow-monitor", text)
            self.assertIn("docs/assets/workflow-monitor-overview.png", text)
            self.assertNotIn("project-maintenance-template", text)
        self.assertIn("User-authored content and recorded data are never translated", english)
        self.assertIn("用户填写的内容和数据记载始终保持原文", chinese)

    def test_bilingual_manual_has_symmetric_pages_and_real_images(self) -> None:
        english = {path.name for path in (ROOT / "docs/en").glob("*.md")}
        chinese = {path.name for path in (ROOT / "docs/zh").glob("*.md")}
        self.assertEqual(english, chinese)
        self.assertEqual(english, {"index.md", "getting-started.md", "workbench.md", "lifecycle.md", "advanced.md", "worktrees.md", "troubleshooting.md", "contributing.md"})
        for name in (
            "workflow-monitor-overview.png",
            "workflow-monitor-settings.png",
            "workflow-monitor-social-preview.png",
        ):
            content = (ROOT / "docs/assets" / name).read_bytes()
            self.assertTrue(content.startswith(b"\x89PNG\r\n\x1a\n"), name)
            self.assertGreater(len(content), 30_000, name)
        for name in ("workflow-monitor-mark.svg",):
            content = (ROOT / "docs/assets" / name).read_text(encoding="utf-8")
            self.assertIn("<svg", content)
            self.assertIn("#0B8F87", content)
        self.assertTrue((ROOT / "docs/assets/workflow-monitor-favicon.png").is_file())
        ico_bytes = (ROOT / "project_hooks/ui/windows/assets/workflow_monitor_icon.ico").read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", ico_bytes, 0)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = {
            (ico_bytes[6 + idx * 16] or 256, ico_bytes[6 + idx * 16 + 1] or 256)
            for idx in range(count)
        }
        self.assertEqual(
            sizes,
            {(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)},
        )

    def test_mkdocs_and_github_yaml_are_valid(self) -> None:
        config = yaml.safe_load((ROOT / "mkdocs.yml").read_text(encoding="utf-8"))
        self.assertEqual(config["site_url"], "https://dawndust.github.io/workflow-monitor/")
        self.assertTrue(config["strict"])
        locales = config["plugins"][1]["i18n"]["languages"]
        self.assertEqual([item["locale"] for item in locales], ["en", "zh"])
        for path in (ROOT / ".github").rglob("*.yml"):
            self.assertIsNotNone(yaml.safe_load(path.read_text(encoding="utf-8")), path)

    def test_repo_gitattributes_covers_build_input_files(self) -> None:
        from project_hooks.infrastructure.git.build_identity import BUILD_INPUT_PATHS
        from project_hooks.infrastructure.system.project_manager import (
            GITATTRIBUTES_BEGIN,
            GITATTRIBUTES_BLOCK,
            GITATTRIBUTES_END,
            extract_block,
        )

        attributes_text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertEqual(
            extract_block(attributes_text, GITATTRIBUTES_BEGIN, GITATTRIBUTES_END),
            GITATTRIBUTES_BLOCK,
        )
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--", *BUILD_INPUT_PATHS],
            cwd=ROOT,
            capture_output=True,
            check=True,
        )
        tracked = [item.decode("utf-8") for item in listed.stdout.split(b"\0") if item]
        self.assertTrue(tracked)
        checked = subprocess.run(
            ["git", "check-attr", "-z", "text", "eol", "--stdin"],
            cwd=ROOT,
            input=b"\0".join(path.encode("utf-8") for path in tracked) + b"\0",
            capture_output=True,
            check=True,
        )
        tokens = checked.stdout.split(b"\0")
        attrs: dict[str, dict[str, str]] = {}
        for idx in range(0, len(tokens) - 2, 3):
            rel = tokens[idx].decode("utf-8")
            name = tokens[idx + 1].decode("utf-8")
            value = tokens[idx + 2].decode("utf-8")
            attrs.setdefault(rel, {})[name] = value
        for rel in tracked:
            if Path(rel).suffix.lower() in {".png", ".ico"}:
                self.assertEqual(attrs[rel].get("text"), "unset", rel)
            else:
                self.assertEqual(attrs[rel].get("eol"), "lf", rel)

    def test_public_runtime_urls_use_canonical_repository(self) -> None:
        paths = (
            ROOT / "scripts/build_release.py",
            ROOT / "project_hooks/infrastructure/system/updater.py",
            ROOT / "project_hooks/infrastructure/system/diagnostics.py",
        )
        combined = "\n".join(path.read_text(encoding="utf-8") for path in paths)
        self.assertIn("DawnDust/workflow-monitor", combined)
        self.assertNotIn("project-maintenance-template", combined)
        headings = re.findall(r"^## (.+)$", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
        self.assertEqual(headings.count("Unreleased"), 1)
        self.assertTrue(any(item.startswith(__version__) for item in headings))
        self.assertIn("1.6.1", headings)

    def test_release_workflow_uses_pinned_attestations_and_sbom(self) -> None:
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("attestations: write", workflow)
        self.assertIn("id-token: write", workflow)
        self.assertIn("workflow-monitor.spdx.json", workflow)
        self.assertIn("actions/attest@1e69f48", workflow)
        self.assertIn("path: dist", workflow)
        self.assertIn("upload-release-assets: false", workflow)
        self.assertIn('"rehearsal/**"', workflow)
        self.assertIn("startsWith(github.ref, 'refs/tags/v')", workflow)
        self.assertIn("actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a # v7.0.1", workflow)
        self.assertIn("retention-days: 7", workflow)
        self.assertIn("dist/authenticode.json", workflow)
        for line in workflow.splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"@[0-9a-f]{40}(?:\s+#|$)")


if __name__ == "__main__":
    unittest.main()
