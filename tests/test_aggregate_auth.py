import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from project_setup.github import API_BASE, GitHubClient, require_project_client
from project_setup.manifest import load_manifest, migrate, read_object

ROOT = Path(__file__).resolve().parents[1]
APP = {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_APP_ID": "7", "PROJECT_SETUP_APP_PRIVATE_KEY": "fake"}


class AggregateAuthenticationTests(unittest.TestCase):
    def setUp(self):
        loader = patch("project_setup.github.load_env_file", return_value=None)
        loader.start()
        self.addCleanup(loader.stop)
        self.config = migrate(load_manifest(ROOT / "project_setup.json"),
                              read_object(ROOT / "config/project/aggregate.example.json"))
        self.repo = "example/web"
        self.install = {"id": 12, "app_id": 7, "account": {"login": "example"}}
        self.scope = {"total_count": 2, "repositories": [{"full_name": "example/web"}, {"full_name": "example/api"}]}

    def client(self):
        return require_project_client(self.repo, aggregate_config=self.config)

    def test_mints_exact_manifest_scope_after_verifying_installations(self):
        with patch.dict(os.environ, APP, clear=True), patch.dict("sys.modules", jwt=Mock()), patch.object(
                GitHubClient, "request_json", side_effect=[self.install, self.install, {"token": "mock"}, self.scope]) as api:
            client = self.client()
        self.assertEqual(client.source, "github-app")
        self.assertEqual(client.token, "mock")
        self.assertEqual([call.args for call in api.call_args_list], [
            ("GET", f"{API_BASE}/repos/example/api/installation"),
            ("GET", f"{API_BASE}/repos/example/web/installation"),
            ("POST", f"{API_BASE}/app/installations/12/access_tokens", {"repositories": ["api", "web"]}),
            ("GET", f"{API_BASE}/installation/repositories?per_page=100&page=1"),
        ])

    def test_rejects_cross_installations_and_mismatched_ids_before_mint(self):
        for second in ({**self.install, "id": 13}, {**self.install, "app_id": 8}, {**self.install, "account": {"login": "other"}}):
            with self.subTest(second=second), patch.dict(os.environ, APP, clear=True), patch.dict(
                    "sys.modules", jwt=Mock()), patch.object(
                        GitHubClient, "request_json", side_effect=[self.install, second]) as api:
                with self.assertRaisesRegex(ValueError, "installation identities"):
                    self.client()
                self.assertTrue(all(call.args[0] == "GET" for call in api.call_args_list))

    def test_workflow_credential_requires_exact_scope_no_pat_fallback(self):
        env = {**APP, "PROJECT_SETUP_TOKEN": "workflow", "PROJECT_SETUP_PAT": "fallback"}
        for response in ({"total_count": 1, "repositories": [{"full_name": "example/web"}]},
                         {"total_count": 3, "repositories": self.scope["repositories"] + [{"full_name": "example/extra"}]},
                         {"total_count": 2, "repositories": [{"full_name": "example/web"}, {"full_name": "other/api"}]},
                         {"total_count": 2, "repositories": [{"full_name": "example/web"}, {"full_name": "EXAMPLE/web"}]}):
            with self.subTest(response=response), patch.dict(os.environ, env, clear=True), patch.object(
                    GitHubClient, "request_json", return_value=response) as api:
                with self.assertRaisesRegex(ValueError, "scope does not match"):
                    self.client()
                self.assertTrue(all(call.args[0] == "GET" for call in api.call_args_list))
        with patch.dict(os.environ, env, clear=True), patch.object(GitHubClient, "request_json", return_value=self.scope):
            self.assertEqual(self.client().token, "workflow")

    def test_scope_pagination_checks_distinct_repositories(self):
        with patch.dict(os.environ, {**APP, "PROJECT_SETUP_TOKEN": "workflow"}, clear=True), patch.object(
                GitHubClient, "request_json", side_effect=[
                    {"total_count": 2, "repositories": [self.scope["repositories"][0]]},
                    {"total_count": 2, "repositories": [self.scope["repositories"][1]]}]) as api:
            self.assertEqual(self.client().token, "workflow")
            self.assertIn("page=2", api.call_args.args[1])

    def test_rejects_cross_owner_manifest_and_unlisted_root_before_api(self):
        self.config["aggregate"]["sources"][1]["repositories"] = ["other/api"]
        with patch.dict(os.environ, APP, clear=True), patch.object(GitHubClient, "request_json") as api:
            with self.assertRaisesRegex(ValueError, "one installation owner"):
                self.client()
            with self.assertRaisesRegex(ValueError, "outside the aggregate"):
                require_project_client("other/repo", aggregate_config=self.config)
            api.assert_not_called()

    def test_verification_errors_do_not_disclose_tokens(self):
        env = {**APP, "PROJECT_SETUP_TOKEN": "workflow", "PROJECT_SETUP_PAT": "fallback"}
        with patch.dict(os.environ, env, clear=True), patch.object(
                GitHubClient, "request_json", side_effect=RuntimeError("secret workflow fallback")):
            with self.assertRaisesRegex(ValueError, "^Unable to verify aggregate installation credential$"):
                self.client()

    def test_explicit_pat_route_preserves_supported_local_qa_path(self):
        with patch.dict(os.environ, {"PROJECT_SETUP_AUTH": "token", "PROJECT_SETUP_PAT": "mock"}, clear=True), patch.object(
                GitHubClient, "request_json") as api:
            self.assertEqual(self.client().source, "PROJECT_SETUP_PAT")
            api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
