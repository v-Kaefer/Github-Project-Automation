from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from project_setup.cli import main
from project_setup.github import project_auth_available
from scripts.validation import validate_pr_body


class ProjectPreviewAuthenticationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.definition = self.root / "project.json"
        self.definition.write_text('{"name":"Board","fields":[{"name":"Status","type":"single_select"}]}', encoding="utf8")
        self.env = {"PROJECT_SETUP_ENV_FILE": str(self.root / "missing.env")}

    def test_selected_auth_mode_controls_offline_preview(self):
        for env in (
            {"PROJECT_SETUP_AUTH": "token", "PROJECT_SETUP_APP_ID": "42", "PROJECT_SETUP_APP_PRIVATE_KEY": "unused"},
            {"PROJECT_SETUP_AUTH": "auto", "PROJECT_SETUP_APP_ID": "42"},
            {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_PAT": "ignored"},
            {"PROJECT_SETUP_AUTH": "app", "PROJECT_SETUP_APP_ID": "42",
             "PROJECT_SETUP_APP_PRIVATE_KEY_FILE": str(self.root / "missing.pem")},
        ):
            with self.subTest(env=env), patch.dict(os.environ, {**self.env, **env}, clear=True), patch(
                    "project_setup.cli.require_project_client") as client, redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["project", "sync", "--repo", "org/repo", "--project-number", "1",
                                       "--file", str(self.definition), "--dry-run"]), 0)
                self.assertIn("Offline Project v2 preview", output.getvalue())
                client.assert_not_called()

    def test_configured_local_auth_recognized_without_minting(self):
        for env in (
            {"PROJECT_SETUP_AUTH": "token", "PROJECT_SETUP_PAT": "mock"},
            {"PROJECT_SETUP_AUTH": " APP ", "PROJECT_SETUP_TOKEN": "mock"},
            {"PROJECT_SETUP_AUTH": "auto", "PROJECT_SETUP_APP_ID": "42", "PROJECT_SETUP_APP_PRIVATE_KEY": "mock"},
        ):
            with self.subTest(env=env), patch.dict(os.environ, {**self.env, **env}, clear=True), patch(
                    "project_setup.github.GitHubClient.request_json") as request:
                self.assertTrue(project_auth_available())
                request.assert_not_called()


class ValidationScriptAuthenticationTests(unittest.TestCase):
    def test_repo_is_passed_in_all_authentication_calls(self):
        args = Namespace(repo="org/repo", pr_number=123, file=None)
        api = Mock()
        api.request_json.return_value = {"body": "pull"}
        api.get_issue.return_value = {"body": "issue"}
        with patch.object(validate_pr_body, "get_token", return_value="fake") as token, patch.object(
                validate_pr_body, "require_client", return_value=api) as client:
            self.assertEqual(validate_pr_body.read_pull_request(args), {"body": "pull"})
            self.assertEqual(validate_pr_body.read_body(args), "issue")
            self.assertEqual([call.args for call in token.call_args_list], [("org/repo",), ("org/repo",)])
            self.assertEqual([call.args for call in client.call_args_list], [("org/repo",), ("org/repo",)])
        with patch.object(validate_pr_body, "read_pull_request", return_value={"body": ""}), patch.object(
                validate_pr_body, "require_client", return_value=api) as client, patch.object(
                validate_pr_body, "upsert_validation_comment") as comment, patch(
                "sys.argv", ["validate_pr_body.py", "--repo", "org/repo", "--pr-number", "123", "--branch", "feat/test",
                             "--comment"]), redirect_stderr(io.StringIO()):
            validate_pr_body.main()
            client.assert_called_once_with("org/repo")
            self.assertEqual(comment.call_args.args[:3], (api, "org/repo", 123))


if __name__ == "__main__":
    unittest.main()
