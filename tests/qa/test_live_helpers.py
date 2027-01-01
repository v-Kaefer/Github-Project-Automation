from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from live_helpers import branch_sha, create_branch, delete_branch, sandbox_client
from live_sandbox import cleanup_resources
from project_setup.github import API_BASE, GitHubClient
from project_setup.project import create_project


class LiveHelperTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=GitHubClient)
        self.repo = "example/disposable"

    @patch.dict("os.environ", {"GITHUB_REPOSITORY": "example/source", "PROJECT_SETUP_PAT": "dummy"}, clear=True)
    def test_rejects_unsafe_sandbox_and_missing_credentials(self):
        for target in ("EXAMPLE/source", "example", "a/b/c", "a/..", "example/source?x"):
            with self.subTest(target=target), self.assertRaises(SystemExit):
                sandbox_client(target)
        with patch.dict("os.environ", {"QA_REPOSITORY": "other/target"}), self.assertRaises(SystemExit):
            sandbox_client(self.repo)
        with patch.dict("os.environ", {"PROJECT_SETUP_PAT": ""}), self.assertRaises(SystemExit):
            sandbox_client(self.repo)
        self.assertIsInstance(sandbox_client(self.repo), GitHubClient)

    def test_git_refs_are_encoded_only_in_urls_and_cleanup_is_scoped(self):
        self.client.request_json.return_value = {"object": {"sha": "commit"}}
        branch = "qa/pr-sync/a+b"
        sha = branch_sha(self.client, self.repo, "main")
        create_branch(self.client, self.repo, branch, sha)
        delete_branch(self.client, self.repo, branch)
        for unsafe in ("main", "qa/../main", "qa/"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                delete_branch(self.client, self.repo, unsafe)
        root = f"{API_BASE}/repos/{self.repo}/git"
        self.assertEqual(self.client.request_json.call_args_list, [
            call("GET", f"{root}/ref/heads/main"),
            call("POST", f"{root}/refs", {"ref": "refs/heads/qa/pr-sync/a+b", "sha": "commit"}),
            call("DELETE", f"{root}/refs/heads/qa/pr-sync/a%2Bb"),
        ])

    def create(self, result):
        self.client.graphql.side_effect = [{"organization": {"id": "OWNER"}}, result]
        with tempfile.TemporaryDirectory() as directory:
            definition = Path(directory) / "project.json"
            definition.write_text('{"name": "QA board"}', encoding="utf-8")
            return create_project(self.client, self.repo, str(definition), owner_type="organization")

    def test_creation_returns_the_exact_identity_and_keeps_json_output(self):
        board = {"number": 42, "id": "NEW", "title": "QA board"}
        output = io.StringIO()
        with redirect_stdout(output):
            created = self.create({"createProjectV2": {"projectV2": board}})
        self.assertEqual(created, board)
        self.assertEqual(json.loads(output.getvalue()), board)
        self.assertEqual(self.client.graphql.call_count, 2)

    def test_unconfirmed_creation_reports_context_without_falling_back_to_title(self):
        for result in (
            {},
            {"createProjectV2": None},
            {"createProjectV2": {"projectV2": {"number": 42}}},
            {"createProjectV2": {"projectV2": {"number": 0, "id": "P"}}},
        ):
            self.client.reset_mock()
            with self.subTest(result=result), self.assertRaisesRegex(RuntimeError, "QA board.*example"):
                self.create(result)
            self.assertEqual(self.client.graphql.call_count, 2)

    def test_cleanup_uses_only_the_new_project_id(self):
        self.client.paginated.return_value = []
        self.client.graphql.side_effect = [
            {"deleteProjectV2": {"projectV2": {"id": "NEW"}}},
            {"organization": {"projectsV2": {
                "nodes": [{"id": "OLD", "title": "QA board", "number": 17}],
                "pageInfo": {"hasNextPage": False},
            }}},
        ]
        for identity in (None, "NEW"):
            errors = cleanup_resources(
                self.client, self.repo, "example", "organization",
                label_name="qa:run-test", milestone_title="QA-test", project_id=identity, milestone_number=None,
            )
            self.assertEqual(errors, [])
        self.assertEqual(self.client.graphql.call_count, 2)
        self.assertEqual(self.client.graphql.call_args_list[0].args[1], {"project": "NEW"})

    def test_cleanup_cannot_confirm_deletion_from_an_unavailable_owner(self):
        self.client.paginated.return_value = []
        self.client.graphql.side_effect = [
            {"deleteProjectV2": {"projectV2": {"id": "NEW"}}},
            {"organization": None},
        ]
        errors = cleanup_resources(
            self.client, self.repo, "example", "organization",
            label_name="qa:run-test", milestone_title="QA-test", project_id="NEW", milestone_number=None,
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("project:", errors[0])
