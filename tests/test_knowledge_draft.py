import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from project_setup.knowledge import init_knowledge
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
