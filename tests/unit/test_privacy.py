from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_hooks.core.events import new_event
from project_hooks.core.privacy import (
    added_json_findings, added_line_categories, sanitize_public_text, sensitive_categories,
)
from project_hooks.infrastructure.persistence.store import append_events, canonical_json, load_events
from project_hooks.ui.cli import commands
from project_hooks.ui.cli.errors import WorkflowError


class PrivacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seed_temp = tempfile.TemporaryDirectory()
        cls.seed_root = Path(cls.seed_temp.name) / "seed"
        cls.seed_root.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(cls.seed_root)], check=True)
        subprocess.run(["git", "-C", str(cls.seed_root), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(cls.seed_root), "config", "user.email", "test@example.invalid"], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.seed_temp.cleanup()

    def _clone_seed(self, directory: str) -> Path:
        root = Path(directory) / "repo"
        shutil.copytree(self.seed_root, root)
        return root

    def test_sanitize_events_preserves_baseline_and_event_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            (root / ".codex").mkdir()
            (root / ".codex/project-maintenance-workflow.json").write_text(
                '{"timezone":"Asia/Shanghai","maintenance_store":{"journal":"maintenance/events.jsonl"},'
                '"branch_policy":{"default_branch":"main"}}\n', encoding="utf-8",
            )
            journal = root / "maintenance/events.jsonl"
            baseline_event = new_event(
                "privacy.baseline", branch="main", task_id=None, payload={"evidence": "stable"},
                timezone="Asia/Shanghai", event_id="baseline-event",
            )
            append_events(journal, root / ".project_hooks", [baseline_event])
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)
            subprocess.run(["git", "-C", str(root), "branch", "research/privacy-fix"], check=True)
            subprocess.run(["git", "-C", str(root), "checkout", "-q", "research/privacy-fix"], check=True)

            private_path = "C:" + chr(92).join(("", "Users", "researcher", "paper.tex"))
            legacy_event = new_event(
                "task.checkpointed", branch="research/privacy-fix", task_id="task-1",
                payload={"current_step": "已整理推导", "evidence": [f"备份位置 {private_path}", "推导核验通过"]},
                timezone="Asia/Shanghai", event_id="legacy-event",
            )
            legacy_event["payload"]["evidence"][0] = f"备份位置 {private_path}"
            journal.write_text(journal.read_text(encoding="utf-8") + canonical_json(legacy_event) + "\n",
                               encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", str(journal)], check=True)

            with patch.object(commands, "ROOT", root), patch.object(commands, "MARKER", root / ".codex/project-maintenance-workflow.json"):
                preview = commands.sanitize_uncommitted_events("main")
                self.assertTrue(preview["preview"])
                result = commands.sanitize_uncommitted_events("main", apply=True)
                events = load_events(journal)
                commands.check_staged_privacy()

            baseline_after = next(event for event in events if event["event_id"] == "baseline-event")
            migrated = next(event for event in events if event["event_id"] == "legacy-event")
            audit = next(event for event in events if event["event_type"] == "privacy.events_sanitized")
            self.assertEqual(baseline_after, baseline_event)
            self.assertEqual(migrated["event_id"], "legacy-event")
            self.assertIn("已整理推导", migrated["payload"]["current_step"])
            self.assertIn("推导核验通过", " ".join(migrated["payload"]["evidence"]))
            self.assertNotIn("researcher", str(migrated))
            self.assertEqual(audit["payload"]["event_ids"], ["legacy-event"])
            self.assertEqual(result["event_count"], 1)

    def test_sanitize_events_is_noop_when_delta_is_already_clean(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            (root / ".codex").mkdir()
            (root / ".codex/project-maintenance-workflow.json").write_text(
                '{"timezone":"Asia/Shanghai","maintenance_store":{"journal":"maintenance/events.jsonl"},'
                '"branch_policy":{"default_branch":"main"}}\n', encoding="utf-8",
            )
            journal = root / "maintenance/events.jsonl"
            clean = new_event("privacy.baseline", branch="main", task_id=None,
                              payload={"evidence": "clean"}, timezone="Asia/Shanghai")
            append_events(journal, root / ".project_hooks", [clean])
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)
            before = journal.read_bytes()

            with patch.object(commands, "ROOT", root), patch.object(commands, "MARKER", root / ".codex/project-maintenance-workflow.json"):
                result = commands.sanitize_uncommitted_events("main", apply=True)

            self.assertFalse(result["sanitized"])
            self.assertEqual(journal.read_bytes(), before)

    def test_event_payload_redacts_private_values_without_losing_research_text(self) -> None:
        private_path = "C:" + chr(92).join(("", "Users", "researcher", "private", "report.md"))
        private_email = "me" + "@" + "qq.com"
        event = new_event(
            "privacy.test", branch="main", task_id="task-1",
            payload={"evidence": [
                f"实验 7 通过；备份 {private_path}；联系 {private_email}",
                "https://example.org/data?view=summary&" + "token" + "=abc123&part=2",
                "relative/path.md remains useful",
            ]}, timezone="Asia/Shanghai",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            append_events(root / "events.jsonl", root, [event])
            stored = load_events(root / "events.jsonl")[0]
        evidence = stored["payload"]["evidence"]
        self.assertIn("实验 7 通过", evidence[0])
        self.assertNotIn("researcher", evidence[0])
        self.assertNotIn(private_email, evidence[0])
        self.assertIn("view=summary", evidence[1])
        self.assertIn("part=2", evidence[1])
        self.assertNotIn("abc123", evidence[1])
        self.assertEqual(evidence[2], "relative/path.md remains useful")
        self.assertEqual(event["task_id"], "task-1")

    def test_scanner_ignores_exact_fixture_but_detects_actual_values(self) -> None:
        private_email = "me" + "@" + "qq.com"
        private_path = "C:" + chr(92).join(("", "Users", "name", "file.txt"))
        self.assertEqual(sensitive_categories("token=ghp_abcdefghijklmnopqrstuvwxyz1234"), set())
        self.assertIn("token", sensitive_categories("ghp_" + "z" * 32))
        self.assertIn("email", sensitive_categories("contact " + private_email))
        self.assertEqual(sensitive_categories(sanitize_public_text(private_path)), set())

    def test_added_line_scanner_handles_json_and_markdown_syntax(self) -> None:
        self.assertEqual(
            added_line_categories(r'{"equation":"$C:\\mathrm{x}$"}', "formula.json"), set(),
        )
        self.assertEqual(
            added_line_categories(r"$f(x) \\mapsto g(x)$", "theory.md"), set(),
        )
        self.assertEqual(
            added_line_categories(r"$$ \\begin{matrix} a & b \\\\ c & d \\end{matrix} $$", "theory.md"),
            set(),
        )
        self.assertIn(
            "absolute_path",
            added_line_categories(r'{"path":"C:\\Users\\researcher\\paper.tex"}', "data.json"),
        )
        self.assertIn(
            "absolute_path",
            added_line_categories(r'{"path":"\\\\server\\share\\paper.tex"}', "data.json"),
        )
        self.assertIn(
            "credential", added_line_categories(r'{"api_key":"not-a-real-key"}', "data.json"),
        )
        self.assertEqual(
            added_json_findings(
                '{\n  "\\u0061pi_key":\n  "private-value"\n}\n',
                {3: '  "private-value"'},
            ),
            {(3, "credential")},
        )

    def test_staged_privacy_reports_unicode_paths_and_added_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            markdown = root / "文档 含空格.md"
            data = root / "数据.json"
            markdown.write_text("# 理论\n", encoding="utf-8")
            data.write_text("{}\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)

            slash = chr(92)
            markdown.write_text(
                "# 理论\n$C:" + slash + "mathrm{x}$\n$$ "
                + slash + "begin{matrix} a & b " + slash * 2 + " c & d "
                + slash + "end{matrix} $$\n",
                encoding="utf-8",
            )
            data.write_text('{"equation":"$C:\\\\mathrm{x}$"}\n', encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            with patch.object(commands, "ROOT", root):
                commands.check_staged_privacy()

                markdown.write_text(
                    markdown.read_text(encoding="utf-8")
                    + "路径示例 C:\\Users\\researcher\\paper.tex\n",
                    encoding="utf-8",
                )
                data.write_text('{"api_key":"private-value"}\n', encoding="utf-8")
                subprocess.run(["git", "-C", str(root), "add", "."], check=True)
                for quote_paths in ("true", "false"):
                    subprocess.run(
                        ["git", "-C", str(root), "config", "core.quotepath", quote_paths], check=True,
                    )
                    with self.assertRaises(WorkflowError) as error:
                        commands.check_staged_privacy()
                    message = str(error.exception)
                    self.assertIn("文档 含空格.md:4: absolute_path", message)
                    self.assertIn("数据.json:1: credential", message)
                    self.assertNotIn("researcher", message)
                    self.assertNotIn("private-value", message)

    def test_staged_privacy_keeps_rename_destination_as_the_findings_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            old = root / "old.md"
            old.write_text("baseline\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)
            renamed = root / "新 文件.md"
            old.rename(renamed)
            credential_example = "to" + "ken=real-value"
            renamed.write_text("baseline\n新增 " + credential_example + "\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)

            with patch.object(commands, "ROOT", root):
                with self.assertRaises(WorkflowError) as error:
                    commands.check_staged_privacy()

            self.assertIn("新 文件.md:2: credential", str(error.exception))
            self.assertNotIn("old.md", str(error.exception))
            self.assertNotIn("real-value", str(error.exception))

    def test_staged_privacy_detects_multiline_json_credentials_on_added_value_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            data = root / "secret settings.json"
            data.write_text('{\n  "api_key":\n  "safe"\n}\n', encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)
            data.write_text('{\n  "api_key":\n  "private-value"\n}\n', encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)

            with patch.object(commands, "ROOT", root):
                with self.assertRaises(WorkflowError) as error:
                    commands.check_staged_privacy()

            self.assertIn("secret settings.json:3: credential", str(error.exception))
            self.assertNotIn("private-value", str(error.exception))

    def test_private_key_block_is_removed_as_a_whole(self) -> None:
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        end = "-----END " + "PRIVATE KEY-----"
        value = "before\n" + begin + "\nsecret-body\n" + end + "\nafter"
        clean = sanitize_public_text(value)
        self.assertIn("before", clean)
        self.assertIn("after", clean)
        self.assertNotIn("secret-body", clean)
        self.assertIn("private_key", sensitive_categories(begin))

    def test_event_keeps_mutable_source_references_for_review_coverage(self) -> None:
        sources = {"event:initial": "digest"}
        payload = {"sources": sources}
        event = new_event("review.recorded", branch="main", task_id="task-1",
                          payload=payload, timezone="Asia/Shanghai")
        sources["event:finish"] = "later-digest"
        self.assertIn("event:finish", event["payload"]["sources"])

    def test_precommit_checks_added_lines_not_existing_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            journal = root / "events.jsonl"
            private_path = "C:" + chr(92).join(("", "Users", "name", "private.txt"))
            private_email = "me" + "@" + "qq.com"
            journal.write_text("old " + private_path + "\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "events.jsonl"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)
            journal.write_text(journal.read_text(encoding="utf-8") + "safe new line\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "events.jsonl"], check=True)
            with patch.object(commands, "ROOT", root):
                commands.check_staged_privacy()
                journal.write_text(journal.read_text(encoding="utf-8") + "contact " + private_email + "\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(root), "add", "events.jsonl"], check=True)
                with self.assertRaises(WorkflowError) as error:
                    commands.check_staged_privacy()
            self.assertIn("email", str(error.exception))
            self.assertNotIn(private_email, str(error.exception))

    def test_latex_math_in_python_and_markdown_does_not_trigger_absolute_path(self) -> None:
        samples = [
            ("study.py", r'f"... $\\pi^2/3-\\pi^4/144$ ..."'),
            ("study.py", r'f"... $\\hat\\beta=\\pi^2/(6\\overline W)$ ..."'),
            ("study.py", r'"# N08 ... $0.84\\,\\kappa^{-1/2} \\propto F^{-1/2}$"'),
            ("study.py", r'f"... $\\sqrt{{2/(\\pi C)}}$ ..."'),
            ("study.py", r'f"$\\pi/2$ and $\\tau_c/t$"'),
            ("study.py", r'f"\\pi^2/3 - \\kappa^{-1/2}"'),
            ("study.py", r'ax.set_title(r"$C:\mathrm{x}$")'),
            ("paper.tex", r"$f:\mathbb{R}\to\mathbb{R}$"),
            ("theory.md", r"$$ a & b \\x\to y $$"),
            ("theory.md", r"$\\hat\beta$"),
            ("script.py", r'"line1\\nfoo/bar"'),
        ]
        for path, text in samples:
            with self.subTest(path=path, text=text):
                self.assertEqual(added_line_categories(text, path), set())
                self.assertEqual(sanitize_public_text(text), text)

    def test_real_unc_drive_and_posix_paths_remain_detected(self) -> None:
        bs = chr(92)
        samples = [
            ("cfg.txt", bs * 2 + "server" + bs + "share"),
            ("cfg.txt", bs * 2 + "server" + bs + "share" + bs + "file.txt"),
            ("cfg.txt", bs * 2 + "192.168.1.1" + bs + "share"),
            ("cfg.txt", bs * 2 + "fs.corp.local" + bs + "dept" + bs + "doc.pdf"),
            ("cfg.txt", bs * 2 + "server" + bs + "share/sub/file.txt"),
            ("cfg.txt", bs * 2 + "MY-PC" + bs + "C$" + bs + "Users" + bs + "alice"),
            ("cfg.txt", bs * 2 + "?" + bs + "C:" + bs + "Users" + bs + "alice" + bs + "file.txt"),
            ("cfg.py", "C:" + bs + "Users" + bs + "alice" + bs + "paper.tex"),
            ("cfg.py", "D:" + "/data/secret.csv"),
            ("note.md", "Cost $5, file C:" + bs + "text" + bs + "secret.txt"),
            ("note.md", "Formula $x$ in C:" + bs + "text.txt"),
            ("note.md", "$C:" + bs + "Users" + bs + "alice$"),
            ("cfg.py", "path = r\"C:" + bs + "text\"; cost = \"$5\""),
            ("note.md", "Cost $5, path " + bs * 2 + "server" + bs + "text" + bs + "secret.txt"),
            ("cfg.sh", "/" + "home/alice/project"),
            ("cfg.sh", "/" + "Users/alice/project"),
        ]
        for path, text in samples:
            with self.subTest(path=path, text=text):
                self.assertEqual(added_line_categories(text, path), {"absolute_path"})
                redacted = sanitize_public_text(text)
                self.assertEqual(added_line_categories(redacted, path), set())

    def test_sql_and_non_secret_placeholders_do_not_trigger_credential(self) -> None:
        samples = [
            ("registry.py", '"DELETE FROM tasks WHERE task_id=? AND status=\'starting\' AND revision=0 AND token=?"'),
            ("registry.py", '"SELECT * FROM t WHERE token=?1"'),
            ("registry.py", '"SELECT * FROM t WHERE token=%s"'),
            ("registry.py", '"SELECT * FROM t WHERE token=%(token)s"'),
            ("registry.py", '"SELECT * FROM t WHERE (token=?)"'),
            ("registry.py", '"SELECT * FROM t WHERE (token=%(token)s)"'),
            ("registry.py", r'"SELECT * FROM t WHERE token=?\n"'),
            ("registry.py", '"SELECT * FROM t WHERE token=:token"'),
            ("registry.py", '"SELECT * FROM t WHERE token=:1"'),
            ("registry.py", '"SELECT * FROM t WHERE token=$1"'),
            ("registry.py", '"SELECT * FROM t WHERE token=@param"'),
            ("app.py", "def start(token=None):"),
            ("app.js", "const cfg = { token: null };"),
            ("app.rb", "token = nil"),
            ("app.js", "token = undefined"),
            ("cli.py", "click.option('--p', password=True)"),
            ("cli.py", "click.option('--p', password=False)"),
            ("app.py", 'token=""'),
            ("app.py", "token=''"),
            ("app.py", "if token == expected:"),
            ("events.jsonl", '{"note":"token=<redacted>"}'),
            ("events.jsonl", '{"url":"https://example.org/a?token=<redacted>&p=1"}'),
        ]
        for path, text in samples:
            with self.subTest(path=path, text=text):
                self.assertEqual(added_line_categories(text, path), set())
                self.assertEqual(sanitize_public_text(text), text)

        self.assertEqual(added_line_categories('{"api_key":""}', "data.json"), set())
        self.assertEqual(added_line_categories('{"api_key":"<redacted>"}', "data.json"), set())
        self.assertEqual(
            added_json_findings('{\n  "api_key":\n  ""\n}\n', {3: '  ""'}),
            set(),
        )
        self.assertEqual(
            added_json_findings('{\n  "api_key":\n  "<redacted>"\n}\n', {3: '  "<redacted>"'}),
            set(),
        )

    def test_real_credentials_remain_detected_and_redaction_is_idempotent(self) -> None:
        tok = "to" + "ken"
        pwd = "pass" + "word"
        key_name = "api_" + "key"
        csec = "client_" + "secret"
        samples = [
            ("cfg.py", f"{tok}=abc123", "abc123"),
            ("cfg.py", f'{pwd}="secret"', "secret"),
            ("cfg.py", f"{pwd}='secret'", "secret"),
            ("cfg.py", f"{key_name}=my_real_key_123", "my_real_key_123"),
            ("cfg.yaml", f"{csec}: supersecret", "supersecret"),
            ("cfg.py", f'if ({tok} := "secret"):', "secret"),
            ("cfg.py", f"connect({tok}=abc123)", "abc123"),
            ("db.py", f'"WHERE {tok} = \'hardcoded-secret\'"', "hardcoded-secret"),
            ("cfg.py", f'{pwd}="None"', "None"),
            ("cfg.py", f'{pwd}="@admin123"', "@admin123"),
            ("cfg.py", f"{pwd}=$2b$12$abcdef123456", "$2b$12$abcdef123456"),
            ("cfg.py", f"https://example.org/data?view=summary&{tok}=abc123&part=2", "abc123"),
        ]
        for path, text, secret_value in samples:
            with self.subTest(path=path, text=text):
                self.assertEqual(added_line_categories(text, path), {"credential"})
                redacted = sanitize_public_text(text)
                self.assertIn("<redacted>", redacted)
                self.assertNotIn(secret_value, redacted)
                self.assertEqual(added_line_categories(redacted, path), set())
                self.assertEqual(sanitize_public_text(redacted), redacted)

        self.assertEqual(
            sanitize_public_text(f"connect({tok}=abc123)"),
            f"connect({tok}=<redacted>)",
        )

    def test_staged_privacy_allows_python_latex_math_and_sql_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._clone_seed(directory)
            script = root / "study.py"
            script.write_text("# baseline\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "baseline"], check=True)

            script.write_text(
                "# baseline\n"
                + r'label1 = f"... $\\pi^2/3-\\pi^4/144$ ..."' + "\n"
                + r'label2 = f"... $\\hat\\beta=\\pi^2/(6\\overline W)$ ..."' + "\n"
                + r'label3 = "# N08 ... $0.84\\,\\kappa^{-1/2} \\propto F^{-1/2}$"' + "\n"
                + r'label4 = f"... $\\sqrt{{2/(\\pi C)}}$ ..."' + "\n"
                + r'label5 = r"$C:\mathrm{x}$"' + "\n"
                + 'sql = "DELETE FROM tasks WHERE task_id=? AND status=\'starting\' AND revision=0 AND token=?"\n'
                + "def lookup(token=None):\n"
                + "    return token == None\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            with patch.object(commands, "ROOT", root):
                commands.check_staged_privacy()


if __name__ == "__main__":
    unittest.main()
