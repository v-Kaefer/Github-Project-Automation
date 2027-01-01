from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class QaWorkflowContractTests(unittest.TestCase):
    def read(self, path: str) -> str:
        return (ROOT / path).read_text(encoding="utf-8")

    def test_qa_source_requires_develop(self):
        text = self.read(".github/workflows/qa-source-branch.yml")
        self.assertIn("pull_request_target:", text)
        self.assertNotIn("actions/checkout", text)
        self.assertIn('branches: ["Q.A"]', text)
        self.assertIn('HEAD_REF" != "develop', text)
        self.assertIn("name: validate-qa-source", text)

    def test_main_source_requires_qa(self):
        text = self.read(".github/workflows/main-source-branch.yml")
        self.assertIn("pull_request_target:", text)
        self.assertNotIn("actions/checkout", text)
        self.assertIn('HEAD_REF" != "Q.A', text)
        self.assertNotIn('HEAD_REF" != "develop', text)
        self.assertIn("name: validate-main-source", text)

    def test_qa_validation_matrix_covers_supported_platforms_and_versions(self):
        text = self.read(".github/workflows/qa-validation.yml")
        for expected in (
            "ubuntu-latest",
            "windows-latest",
            "macos-latest",
            'python: "3.11"',
            'python: "3.12"',
            'python: "3.13"',
            'python: "3.14"',
            "tests/qa",
            "make doctor",
            "python -m build",
            "name: qa-gate",
            "needs: [repository-quality, compatibility, package-artifact]",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_live_workflow_uses_protected_environment_without_deployment_records(self):
        text = self.read(".github/workflows/qa-live.yml")
        self.assertIn("environment:", text)
        self.assertIn("name: qa", text)
        self.assertIn("deployment: false", text)
        self.assertIn("name: qa-live-gate", text)
        self.assertIn("vars.QA_REPOSITORY", text)
        self.assertIn("secrets.QA_PROJECT_SETUP_PAT", text)
        self.assertIn("tests/qa/live_sandbox.py", text)
        self.assertIn("tests/qa/live_pr_sync.py", text)
        self.assertIn("QA_REPOSITORY must not be the source repository", text)

    def test_live_qa_is_reusable_only_and_guardrail_gated(self):
        live = self.read(".github/workflows/qa-live.yml")
        metadata = self.read(".github/workflows/pr-metadata.yml")

        self.assertIn("workflow_call:", live)
        self.assertNotIn("push:", live)
        self.assertNotIn("workflow_dispatch:", live)
        self.assertIn("group: qa-live-sandbox", live)
        self.assertIn("cancel-in-progress: true", live)
        self.assertIn("ref: ${{ inputs.checkout_ref }}", live)

        self.assertIn("pull_request_target:", metadata)
        self.assertIn("needs: validate-pr", metadata)
        self.assertIn("needs.validate-pr.result == 'success'", metadata)
        self.assertIn("github.event.pull_request.head.ref == 'Q.A'", metadata)
        self.assertIn("github.event.pull_request.base.ref == 'main'", metadata)
        self.assertIn("uses: ./.github/workflows/qa-live.yml", metadata)

    def test_live_candidate_is_verified_before_install_and_sandbox_credentials(self):
        live = self.read(".github/workflows/qa-live.yml")
        caller = self.read(".github/workflows/pr-metadata.yml")
        self.assertIn("checkout_ref: refs/heads/Q.A", caller)
        self.assertNotIn("secrets: inherit", caller)
        self.assertIn("secrets:\n      QA_PROJECT_SETUP_PAT: ${{ secrets.QA_PROJECT_SETUP_PAT }}", caller)
        self.assertIn("workflow_call:\n    secrets:\n      QA_PROJECT_SETUP_PAT:\n        required: true", live)
        self.assertIn("HEAD_REPO: ${{ github.event.pull_request.head.repo.full_name }}", live)
        self.assertIn("EXPECTED_SHA: ${{ github.event.pull_request.head.sha }}", live)
        self.assertLess(live.index('"$HEAD_REPO" != "$GITHUB_REPOSITORY"'), live.index("actions/checkout"))
        self.assertLess(live.index('"$CHECKOUT_REF" != "refs/heads/Q.A"'), live.index("actions/checkout"))
        self.assertLess(live.index("actions/checkout"), live.index("git rev-parse HEAD"))
        self.assertLess(live.index('"$candidate" != "$EXPECTED_SHA"'), live.index("pip install"))
        self.assertLess(live.index('"$candidate" != "$EXPECTED_SHA"'), live.index("secrets.QA_PROJECT_SETUP_PAT"))
        self.assertIn('"${QA_REPOSITORY,,}" == "${GITHUB_REPOSITORY,,}"', live)

    def test_live_pr_number_is_validated_and_never_interpolated_in_shell(self):
        live = self.read(".github/workflows/qa-live.yml")
        self.assertEqual(live.count("${{ inputs.pr_number }}"), 1)
        self.assertIn("PR_NUMBER: ${{ inputs.pr_number }}", live)
        self.assertIn('! "$PR_NUMBER" =~ ^[1-9][0-9]*$', live)
        self.assertIn('"$PR_NUMBER" != "$EVENT_PR_NUMBER"', live)
        self.assertEqual(live.count('--run-id "pr-${PR_NUMBER}-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"'), 5)

    def test_live_aggregate_is_required_after_review_and_uses_explicit_fixtures(self):
        live = self.read(".github/workflows/qa-live.yml")
        for variable in (
            "QA_AGGREGATE_AUTHORIZED", "QA_AGGREGATE_REPOSITORY_A", "QA_AGGREGATE_REPOSITORY_B",
            "QA_AGGREGATE_ISSUE_A", "QA_AGGREGATE_ISSUE_B",
        ):
            self.assertIn("vars." + variable, live)
        self.assertLess(live.index("git rev-parse HEAD"), live.index("tests/qa/live_aggregate.py"))
        self.assertIn('--source-repo "$GITHUB_REPOSITORY"', live)
        self.assertIn("PROJECT_SETUP_PAT: ${{ secrets.QA_PROJECT_SETUP_PAT }}", live)
        self.assertNotIn("continue-on-error", live)

    def test_live_sandbox_prunes_only_prefixed_stale_resources(self):
        text = self.read("tests/qa/live_sandbox.py")
        for expected in (
            'QA_LABEL_PREFIX = "qa:run-"',
            'QA_MILESTONE_PREFIX = "QA-"',
            'QA_PROJECT_PREFIX = "QA validation "',
            "def cleanup_stale_resources(",
            "title.startswith(QA_PROJECT_PREFIX)",
            "title.startswith(QA_MILESTONE_PREFIX)",
            "name.startswith(QA_LABEL_PREFIX)",
            "Q.A stale cleanup failed before creating new resources",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_live_pr_sync_verifies_structured_metadata_on_non_default_base(self):
        text = self.read("tests/qa/live_pr_sync.py")
        workflow = self.read(".github/workflows/qa-live.yml")

        for expected in (
            "DEFAULT_SYNC_CONFIG",
            "apply_pr_sync(",
            'config["labelPrefixes"] = ["type:", "priority:", "test:"]',
            "pr_labels=passed",
            "pr_milestone=passed",
            "pr_assignees=passed",
            "project_v2_task_status=passed",
            "non_default_base_branch=passed",
            "pr_sync_structured_metadata=passed",
            "pr_sync_cleanup=passed",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

        self.assertIn("python tests/qa/live_pr_sync.py", workflow)
        self.assertIn("PROJECT_SETUP_PAT: ${{ secrets.QA_PROJECT_SETUP_PAT }}", workflow)

    def test_old_qa_deployment_history_is_cleaned_after_live_qa(self):
        metadata = self.read(".github/workflows/pr-metadata.yml")
        cleanup = self.read("tests/qa/cleanup_deployments.py")

        for expected in (
            "qa-deployment-cleanup:",
            "needs: qa-live",
            "always()",
            "deployments: write",
            "tests/qa/cleanup_deployments.py",
            "--environment qa",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, metadata)

        self.assertIn("REPOSITORY_ROOT = Path(__file__).resolve().parents[2]", cleanup)
        self.assertIn("sys.path.insert(0, str(REPOSITORY_ROOT))", cleanup)
        self.assertIn("/deployments?environment=", cleanup)
        self.assertIn('"state": "inactive"', cleanup)
        self.assertIn('"DELETE"', cleanup)
        self.assertIn("--environment must be exactly 'qa'", cleanup)

    def test_cleanup_cli_imports_from_outside_repository_without_pythonpath(self):
        script = ROOT / "tests/qa/cleanup_deployments.py"
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)

        with tempfile.TemporaryDirectory() as temporary_directory:
            result = subprocess.run(
                [sys.executable, str(script), "--help"],
                cwd=temporary_directory,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

        self.assertEqual(result.returncode, 0, msg=result.stderr or result.stdout)
        self.assertIn("Clean historical GitHub deployments", result.stdout)

    def test_issue_generation_is_manual_and_requires_explicit_confirmation(self):
        text = self.read(".github/workflows/qa-issue-generation.yml")
        self.assertIn("workflow_dispatch", text)
        self.assertNotIn("push:", text)
        self.assertIn("RUN_NON_IDEMPOTENT_TEST", text)
        self.assertIn("tests/qa/live_issue_generation.py", text)


if __name__ == "__main__":
    unittest.main()
