from __future__ import annotations

import io
import urllib.error
import unittest
from unittest.mock import Mock, patch

from project_setup.github import API_BASE, HTTP_TIMEOUT_SECONDS, GitHubClient, GitHubRequestError, get_token_source


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self) -> bytes:
        return b"{}"


class GitHubClientTests(unittest.TestCase):
    def test_mutation_transport_failure_is_not_retried(self):
        client = GitHubClient("token")
        with patch(
            "project_setup.github.urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection lost"),
        ) as urlopen:
            with self.assertRaises(GitHubRequestError):
                client.request_json("POST", f"{API_BASE}/repos/owner/repository/issues", {"title": "Example"})
        self.assertEqual(urlopen.call_count, 1)

    def test_request_uses_finite_timeout(self):
        client = GitHubClient("token")
        with patch("project_setup.github.urllib.request.urlopen", return_value=_Response()) as urlopen:
            self.assertEqual(client.request_json("GET", f"{API_BASE}/repos/owner/repository"), {})
        self.assertEqual(urlopen.call_args.kwargs["timeout"], HTTP_TIMEOUT_SECONDS)

    def test_non_github_api_url_is_rejected_before_opening_connection(self):
        client = GitHubClient("token")
        with patch("project_setup.github.urllib.request.urlopen") as urlopen:
            with self.assertRaisesRegex(ValueError, "Unsupported GitHub API URL"):
                client.request_json("GET", "https://example.com/resource")
        urlopen.assert_not_called()

    def test_app_targets_only_the_requested_repository(self):
        env = {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_APP_ID": "1", "PROJECT_SETUP_APP_PRIVATE_KEY": "fake"}
        with patch.dict("os.environ", env, clear=True), patch.dict("sys.modules", jwt=Mock()), patch.object(
            GitHubClient, "request_json", side_effect=[{"id": 12}, {"token": "mock"}]
        ) as request:
            self.assertEqual(get_token_source("org/target"), ("mock", "github-app"))
            self.assertEqual(request.call_args_list[0].args, ("GET", f"{API_BASE}/repos/org/target/installation"))
            request.assert_called_with("POST", f"{API_BASE}/app/installations/12/access_tokens", {"repositories": ["target"]})

    def test_app_diagnostics_and_mismatched_installation_never_mint(self):
        env = {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_APP_ID": "1", "PROJECT_SETUP_APP_PRIVATE_KEY": "fake",
               "PROJECT_SETUP_APP_INSTALLATION_ID": "34"}
        with patch.dict("os.environ", env, clear=True), patch.dict("sys.modules", jwt=Mock()), patch.object(
            GitHubClient, "request_json", return_value={"id": 12}
        ) as request:
            self.assertEqual(get_token_source("org/target", mint=False), (None, "github-app-configured"))
            request.assert_not_called()
            with self.assertRaises(SystemExit):
                get_token_source("org/target")
            request.assert_called_once_with("GET", f"{API_BASE}/repos/org/target/installation")

    def test_app_mode_does_not_silently_use_pat(self):
        from project_setup.github import require_project_client
        with patch.dict("os.environ", {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_PAT": "fallback"}, clear=True):
            with self.assertRaises(SystemExit):
                require_project_client("org/repo")

    def test_disguised_workflow_credential_fails_before_any_write(self):
        env = {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_TOKEN": "mock", "PROJECT_SETUP_PAT": "fallback"}
        with patch.dict("os.environ", env, clear=True), patch.object(GitHubClient, "request_json", return_value={}) as api:
            with self.assertRaisesRegex(ValueError, "Unverified"):
                get_token_source("org/repo")
            api.assert_called_once_with("GET", f"{API_BASE}/installation/repositories?per_page=1")

    @patch.object(GitHubClient, "request_json", return_value={"repositories": [{"id": 1}]})
    def test_app_respects_project_opt_out_in_combined_router(self, installation):
        from project_setup import pr_sync_router as router
        env = {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_TOKEN": "mock"}
        with patch.dict("os.environ", env, clear=True), patch.object(router, "get_project_pat") as pat, patch.object(
            router, "load_event", return_value={}
        ), patch.object(router, "load_sync_config", return_value={"syncProject": False}), patch.object(
            router, "apply_routed_pr_sync", return_value=0
        ) as route:
            self.assertEqual(router.main(["--repo", "org/repo", "--event-path", "unused"]), 0)
            self.assertIsNone(route.call_args.kwargs["project_client"])
            pat.assert_not_called()

    @patch.object(GitHubClient, "request_json", return_value={"repositories": [{"id": 1}]})
    def test_app_is_reused_by_sync_router(self, installation):
        from project_setup import pr_sync_router as router
        env = {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_TOKEN": "mock"}
        with patch.dict("os.environ", env, clear=True), patch.object(router, "get_project_pat") as pat, patch.object(
            router, "load_event", return_value={}
        ), patch.object(router, "resolve_project_number", return_value=(1, "explicit")), patch.object(
            router, "apply_routed_pr_sync", return_value=0
        ) as route:
            self.assertEqual(router.main(["--repo", "org/repo", "--event-path", "unused"]), 0)
            self.assertIs(route.call_args.args[0], route.call_args.kwargs["project_client"])
            pat.assert_not_called()

    @patch.object(GitHubClient, "request_json", return_value={"repositories": [{"id": 1}]})
    def test_workflow_app_token_is_preferred_without_private_key_material(self, installation):
        with patch.dict("os.environ", {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_TOKEN": "short-lived-token"}, clear=True):
            token, source = get_token_source("owner/repository")
        self.assertEqual(token, "short-lived-token")
        self.assertEqual(source, "github-app")


if __name__ == "__main__":
    unittest.main()
