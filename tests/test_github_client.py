from __future__ import annotations

import io
from email.message import Message
import urllib.request
import urllib.response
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
    def setUp(self):
        # No local developer .env can change the credentials used by these tests.
        loader = patch("project_setup.github.load_env_file", return_value=None)
        loader.start()
        self.addCleanup(loader.stop)

    @staticmethod
    def _http_response(request, status, location=None, body=b"{}"):
        headers = Message()
        if location:
            headers["Location"] = location
        response = urllib.response.addinfourl(io.BytesIO(body), headers, request.full_url, status)
        response.msg = "Found" if status == 302 else "OK"
        return response

    def test_same_origin_rename_preserves_bearer_and_validates_each_hop(self):
        calls = []
        def transport(req):
            calls.append((req.full_url, req.get_header("Authorization")))
            if len(calls) == 1:
                return self._http_response(req, 302, "/repos/owner/renamed")
            if len(calls) == 2:
                return self._http_response(req, 302, f"{API_BASE}/repositories/42")
            return self._http_response(req, 200, body=b'{"id": 42}')
        with patch.object(urllib.request.HTTPSHandler, "https_open", side_effect=transport):
            self.assertEqual(GitHubClient("fake-token").request_json("GET", f"{API_BASE}/repos/owner/old"), {"id": 42})
        self.assertEqual(calls, [
            (f"{API_BASE}/repos/owner/old", "Bearer fake-token"),
            (f"{API_BASE}/repos/owner/renamed", "Bearer fake-token"),
            (f"{API_BASE}/repositories/42", "Bearer fake-token"),
        ])

    def test_cross_origin_redirect_is_rejected_before_transport(self):
        for location in ("https://example.test/secret", "https://api.github.com.example.test/",
                         "http://api.github.com/repos/owner/renamed", "https://api.github.com:444/"):
            with self.subTest(location=location), patch.object(
                    urllib.request.HTTPSHandler, "https_open",
                    side_effect=lambda req: self._http_response(req, 302, location)) as https, patch.object(
                        urllib.request.HTTPHandler, "http_open") as http:
                with self.assertRaisesRegex(ValueError, "redirect to unsupported origin"):
                    GitHubClient("fake-token").request_json("GET", f"{API_BASE}/repos/owner/old")
                self.assertEqual(https.call_count, 1)
                http.assert_not_called()

    def test_mutation_transport_failure_is_not_retried(self):
        client = GitHubClient("token")
        with patch(
            "project_setup.github._open_github_request",
            side_effect=urllib.error.URLError("connection lost"),
        ) as urlopen:
            with self.assertRaises(GitHubRequestError):
                client.request_json("POST", f"{API_BASE}/repos/owner/repository/issues", {"title": "Example"})
        self.assertEqual(urlopen.call_count, 1)

    def test_request_uses_finite_timeout(self):
        client = GitHubClient("token")
        with patch("project_setup.github._open_github_request", return_value=_Response()) as urlopen:
            self.assertEqual(client.request_json("GET", f"{API_BASE}/repos/owner/repository"), {})
        self.assertEqual(urlopen.call_args.kwargs["timeout"], HTTP_TIMEOUT_SECONDS)

    def test_non_github_api_url_is_rejected_before_opening_connection(self):
        client = GitHubClient("token")
        with patch("project_setup.github._open_github_request") as urlopen:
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
