import argparse
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from project_setup.knowledge import (
    MAP, diff_paths, init_knowledge, load_knowledge, register_knowledge, select_context,
)


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "repo"
        example = Path(__file__).parent / "fixtures/knowledge.example.json"
        self.data = json.loads(example.read_text(encoding="utf-8"))
        self.index = self.root / MAP

    def seed(self):
        init_knowledge(self.root, dry_run=False)
        self.index.write_text(json.dumps(self.data), encoding="utf-8")

    def cli(self, action, *args):
        parser = argparse.ArgumentParser()
        register_knowledge(parser.add_subparsers())
        ns = parser.parse_args(["knowledge", action, "--root", str(self.root), *args])
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(ns.func(ns), 0)
        return json.loads(output.getvalue())

    def test_preview_create_validate_preserve(self):
        self.assertEqual(len(self.cli("init")["created"]), 5)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        readme = self.root / "README.md"
        readme.write_bytes(b"human\r\n")
        self.assertEqual(self.cli("init", "--apply")["skipped"], ["README.md"])
        self.assertEqual(self.cli("init", "--apply")["created"], [])
        self.assertEqual(readme.read_bytes(), b"human\r\n")
        self.assertEqual(self.cli("validate"), {"valid": True, "ids": []})
        self.assertEqual(self.cli("context", "src/app.py")["unmapped"], ["src/app.py"])

    def test_normalized_globs_cycles_and_unmapped(self):
        self.seed()
        paths = [r"src\cart\api.py", "src/cart/api.py", "src/cart/tests/app.py", "Src/foo", "src/api.py"]
        result = self.cli("context", *paths)
        self.assertEqual(result["unmapped"], ["Src/foo"])
        self.assertEqual(result["matches"], {"src/api.py": ["FEAT-01"], "src/cart/api.py": ["PAGE-01"],
                                             "src/cart/tests/app.py": ["PAGE-01"]})
        self.assertEqual(result["ids"], ["ADR-01", "FEAT-01", "LESSON-01", "PAGE-01"])
        self.assertEqual(self.cli("context", "src/cart/app.py")["documents"],
                         ["AGENTS.md", "README.md", "docs/STATE.md"])

    def test_exact_and_tied_globs_independent_of_order(self):
        self.data["entries"][2]["paths"] = [r"src\cart\**\*.py"]
        self.data["entries"][3]["paths"] = ["src/cart/app.py"]
        self.seed()
        paths = ["src/cart/app.py", "src/cart/a.py"]
        result = select_context(self.root, paths)
        self.assertEqual(result["matches"], {paths[0]: ["LESSON-01"], paths[1]: ["ADR-01", "PAGE-01"]})
        self.data["entries"].reverse()
        self.seed()
        self.assertEqual(result, select_context(self.root, reversed(paths)))

    def test_unsafe_paths(self):
        self.seed()
        for name in ("../x", "a/../x", "x//y", "C:bad", "D:\\x", "/tmp", r"\\server\share",
                     "a/.git/config", "x:ads", "a\x00b", "NUL.md", "a/.. /b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                select_context(self.root, [name])

    def test_no_writes_through_directory_link(self):
        self.root.mkdir()
        outside = self.root.parent / "outside"
        outside.mkdir()
        link = self.root / "docs"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            # Restricted Windows runners cannot create links. Simulate lstat on a junction.
            from types import SimpleNamespace
            import stat
            real_stat = Path.lstat
            junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            self.enterContext(patch.object(Path, "lstat", lambda p: junction if p == link else real_stat(p)))
        with self.assertRaisesRegex(ValueError, "Link"):
            init_knowledge(self.root, dry_run=False)
        with self.assertRaisesRegex(ValueError, "Link"):
            init_knowledge(link, dry_run=False)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.root / "README.md").exists())

    def test_reject_invalid_contracts(self):
        entry = self.data["entries"][0]
        for key, value in (("id", "PAGE-01"), ("id", "#bad"), ("refs", ["UNKNOWN"]),
                           ("kind", "link"), ("document", "gone.md"), ("document", "../outside.md"),
                           ("paths", ["../bad"]), ("paths", ["a**"]), ("paths", ["a/b", "a\\b"])):
            original = entry[key]
            entry[key] = value
            self.seed()
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                load_knowledge(self.root)
            entry[key] = original
        self.index.write_text('{"schemaVersion":1,"entries":[],"entries":[]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
            load_knowledge(self.root)

    def test_local_git_rename_both_paths_and_bad_ref(self):
        self.seed()

        def git(*args):
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                            "-c", "commit.gpgsign=false", *args], cwd=self.root, env=os.environ.copy(), check=True, capture_output=True)

        git("init")
        old = self.root / "src/cart/old file.py"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"example")
        git("add", "src")
        git("commit", "-m", "before")
        old.rename(self.root / "new file.py")
        git("add", "-A")
        git("commit", "-m", "after")
        result = self.cli("context", "--diff", "HEAD~1")
        self.assertEqual(result["matches"], {"src/cart/old file.py": ["PAGE-01"]})
        self.assertIn("new file.py", result["unmapped"])
        self.assertEqual(diff_paths(self.root, "HEAD"), [])
        with self.assertRaises(ValueError):
            diff_paths(self.root, "--output=oops")
        self.assertFalse((self.root / "oops").exists())
