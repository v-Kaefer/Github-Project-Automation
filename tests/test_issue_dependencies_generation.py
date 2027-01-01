from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest

from project_setup.issues import generate_issues


class FakeGitHub:
    def __init__(self):
        self.created = []
        self.dependencies = {}
        self.mutations = []
        self.fail_readback = False
        self.ambiguous = False

    def create_issue(self, repo, title, body, labels):
        number = len(self.created) + 1
        row = {"number": number, "id": 1000 + number, "title": title, "body": body, "labels": labels}
        self.created.append(row)
        return row

    def paginated(self, url):
        return self.dependencies.get(url, [])

    def request_json(self, method, url, payload=None):
        if method == "GET" and url.endswith("/labels/status%3Ablocked"):
            return {"name": "status:blocked"}
        assert method == "POST"
        self.mutations.append((url, payload))
        if not self.fail_readback:
            self.dependencies.setdefault(url, []).append({"id": payload["issue_id"]})
        if self.ambiguous:
            raise TimeoutError("Synthetic timeout after write")
        return {}


class IssueDependenciesGenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "backlog.json"
        self.repo = "team/web"
        self.client = FakeGitHub()
        self.data = {"defaultIssueLabels": ["status:backlog"], "phases": [{"stories": [
            {"storyId": "US-1", "title": "Feature B", "dependsOn": ["T-2.1"], "tasks": [
                {"taskId": "T-1.1", "title": "Blocked task", "dependsOn": ["T-2.1"]}]},
            {"storyId": "US-2", "title": "Feature A", "tasks": ["T-2.1 | Prerequisite"]},
        ]}]}

    def run_generation(self, dry=False):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            generate_issues(self.client, self.repo, str(self.path), dry_run=dry)
        return out.getvalue()

    def test_dry_run_no_writes(self):
        output = self.run_generation(dry=True)
        self.assertFalse(self.client.created)
        self.assertFalse(self.client.mutations)
        self.assertLess(output.index("Feature A"), output.index("Feature B"))
        self.assertIn("status:blocked", output)
        self.assertIn("Native blocked_by prerequisites: T-2.1", output)

    def test_topological_creation_body_and_native_dependency_db_id(self):
        self.run_generation()
        rows = self.client.created
        self.assertEqual([row["title"] for row in rows],
                         ["Feature A", "T-2.1 | Prerequisite", "Feature B", "Blocked task"])
        for row in rows[2:]:
            self.assertIn("status:blocked", row["labels"])
            self.assertNotIn("status:backlog", row["labels"])
            self.assertIn("<!-- gpa:dependencies:start", row["body"])
            self.assertIn("#2", row["body"])
        self.assertIn("Parent story: US-1 (#3)", rows[3]["body"])
        self.assertEqual(self.client.mutations, [
            ("https://api.github.com/repos/team/web/issues/3/dependencies/blocked_by", {"issue_id": 1002}),
            ("https://api.github.com/repos/team/web/issues/4/dependencies/blocked_by", {"issue_id": 1002}),
        ])

    def test_validation_entire_graph_before_write(self):
        original = deepcopy(self.data)
        invalid = [
            {"dependsOn": ["missing"]},
            {"dependsOn": ["T-2.1", "t-2.1"]},
            {"dependsOn": ["US-1"]},
            {"dependsOn": ["T-1.1"]},  # parent/child cycle
            {"storyId": "us-2"},
            {"dependsOn": "T-2.1"},
            {"labels": ["status:unknown"], "dependsOn": ["T-2.1"]},
        ]
        for change in invalid:
            with self.subTest(change=change):
                self.data = deepcopy(original)
                self.data["phases"][0]["stories"][0].update(change)
                with self.assertRaises(ValueError):
                    self.run_generation()
                self.assertEqual(self.client.created, [])
                self.assertEqual(self.client.mutations, [])

    def test_native_ambiguous_write_recovered_and_partial_error(self):
        self.client.ambiguous = True
        self.run_generation()
        self.assertEqual(len(self.client.mutations), 2)
        self.client = FakeGitHub()
        self.client.fail_readback = True
        with self.assertRaisesRegex(RuntimeError, "partially applied"):
            self.run_generation()
        self.assertEqual(len(self.client.created), 3)
        self.assertEqual(len(self.client.mutations), 1)

    def test_legacy_backlog_unchanged(self):
        self.data = {"phases": [{"stories": [{"title": "Old story", "tasks": ["Old task", {"title": "Other"}]}]}]}
        self.run_generation()
        self.assertEqual([row["title"] for row in self.client.created], ["Old story", "Old task", "Other"])
        self.assertIn("Parent story: US-XX (#1)", self.client.created[1]["body"])
        self.assertFalse(self.client.mutations)

    def test_setup_apply_validates_graph_before_other_mutations(self):
        from unittest.mock import patch
        from project_setup.runner import run_project_setup
        self.data["phases"][0]["stories"][0]["dependsOn"] = ["missing"]
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        with patch("project_setup.runner.sync_labels") as labels:
            with self.assertRaises(ValueError):
                run_project_setup(self.client, self.repo,
                                  {"backlogManifestFile": str(self.path), "labelsFile": "example.json"},
                                  dry_run=False, run_labels=True, run_milestones=False,
                                  run_project_creation=False, run_issue_generation=True,
                                  link_subissues=False)
            labels.assert_not_called()
