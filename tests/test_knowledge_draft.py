import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from project_setup.knowledge import diff_paths, init_knowledge, select_context
from project_setup.knowledge_draft import draft


class DraftTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        init_knowledge(self.root, dry_run=False)
        fixture = Path(__file__).parent / "fixtures/knowledge.example.json"
        (self.root / "docs/path-map.json").write_bytes(fixture.read_bytes())
        self.git("init", "-q")
        self.commit()
        (self.root / "src").mkdir()
        (self.root / "src/new.py").write_text("private source", encoding="utf8")
        (self.root / "unmapped.md").write_text("other", encoding="utf8")
        self.commit()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=os.environ.copy(), capture_output=True, check=True)

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "fixture")

    def test_preview_and_rerun_protect_human_draft(self):
        args = {"base": "HEAD^", "pr": "https://github.com/example/demo/pull/10"}
        preview = draft(self.root, **args)
        path = self.root / preview["draft"]
        self.assertFalse(path.exists())
        self.assertEqual(preview["unmapped"], ["unmapped.md"])
        self.assertEqual(preview["ids"], ["FEAT-01"])
        self.assertEqual(draft(self.root, **args, apply=True)["status"], "created")
        self.assertNotIn("private source", path.read_text(encoding="utf8"))
        self.assertEqual(draft(self.root, **args, apply=True)["status"], "unchanged")
        path.write_bytes(b"review note")
        self.assertEqual(draft(self.root, **args, apply=True)["status"], "human-edit")
        self.assertEqual(path.read_bytes(), b"review note")
        self.commit()
        self.assertEqual(draft(self.root, base="HEAD^", apply=True)["status"], "empty")

    def test_reject_untrusted_input(self):
        for args in ({"base": "--help"}, {"base": "HEAD", "pr": "file:///secret"}):
            with self.assertRaises(ValueError):
                draft(self.root, **args)

    def test_directory_replaced_by_file_keeps_deleted_context(self):
        (self.root / "src/new.py").unlink()
        (self.root / "src").rmdir()
        (self.root / "src").write_text("replacement", encoding="utf8")
        self.commit()

        paths = diff_paths(self.root, "HEAD^")
        self.assertEqual(set(paths), {"src", "src/new.py"})
        context = select_context(self.root, paths)
        self.assertEqual(context["matches"], {"src": ["FEAT-01"], "src/new.py": ["FEAT-01"]})
        preview = draft(self.root, base="HEAD^")
        self.assertEqual(preview["matches"], context["matches"])
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(draft(self.root, base="HEAD^", apply=True)["status"], "created")

    def test_cli_invalid_input_distinguished_from_preserved_draft(self):
        def cli(*args):
            return subprocess.run(
                [sys.executable, "-B", "-m", "project_setup", "knowledge", "draft",
                 "--root", str(self.root), *args], capture_output=True, text=True,
                cwd=Path(__file__).resolve().parents[1],
                env=dict(os.environ, PROJECT_SETUP_ENV_FILE=str(self.root / "absent.env")),
            )

        for flags in (("--diff", "HEAD", "--pr", "file:///secret"),
                      ("--diff", "missing-revision")):
            result = cli(*flags)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("Configuration error:", result.stderr)
        self.assertEqual(cli().returncode, 2)
        preview = draft(self.root, base="HEAD^", apply=True)
        (self.root / preview["draft"]).write_text("human edit", encoding="utf8")
        edited = cli("--diff", "HEAD^", "--apply")
        self.assertEqual(edited.returncode, 1)
        self.assertEqual(json.loads(edited.stdout)["status"], "human-edit")
