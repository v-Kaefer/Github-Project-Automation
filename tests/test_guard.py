import argparse
from copy import deepcopy
import unittest
from unittest.mock import patch

from project_setup.guard import guard, register_guard
from project_setup.github import API_BASE

REPO = "example/api"
BASE = f"{API_BASE}/repos/{REPO}"


class Sandbox:
    def __init__(self):
        self.issue = {"number": 7, "state": "open", "state_reason": None, "labels": [],
                      "node_id": "I_7", "updated_at": "today", "repository_url": BASE}
        self.pull = {"number": 9, "node_id": "P_9", "body": "Closes #7", "updated_at": "today",
                     "head": {"repo": {"full_name": REPO}, "ref": "feat/7"},
                     "base": {"repo": {"full_name": REPO}, "ref": "main"},
                     "state": "open", "draft": False}
        self.other = []
        self.branch = "main"
        self.links = []
        self.partial = False
        self.sync = True
        self.writes = []

    def get_issue(self, repo, number):
        assert (repo, number) == (REPO, 7)
        return deepcopy(self.issue)

    def paginated(self, url):
        assert url == BASE + "/pulls?state=all"
        return deepcopy([self.pull, *self.other])

    def update_issue(self, repo, number, payload):
        assert (repo, number) == (REPO, 7)
        self.writes.append(payload)
        self.issue.update(payload)
        return self.issue

    def request_json(self, method, url, payload=None):
        if url == BASE and method == "GET":
            return {"full_name": REPO, "default_branch": self.branch}
        assert url == BASE + "/pulls/9"
        if method == "PATCH":
            self.writes.append(payload)
            self.pull.update(payload)
            if self.sync:
                self.links.append({"id": "I_7"})
        else:
            assert method == "GET"
        return deepcopy(self.pull)

    def graphql(self, query, variables):
        assert "closingIssuesReferences" in query and variables == {"id": "P_9"}
        return {"node": {"id": "P_9", "closingIssuesReferences": {
            "nodes": self.links, "totalCount": len(self.links), "pageInfo": {"hasNextPage": self.partial},
        }}}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.client = Sandbox()
        self.issue = self.client.issue
        self.pull = self.client.pull

    def run_guard(self, policy="code", confirm=None, append=False):
        return guard(self.client, REPO, 7, policy=policy, pr=9, allow_body_append=append, confirm=confirm)

    def test_report_and_code_reopen_reviewed_once(self):
        self.issue.update(state="closed", state_reason="completed")
        self.assertEqual(self.run_guard("report")["action"], "skip")
        plan = self.run_guard()
        self.assertEqual(plan["action"], "reopen")
        self.assertFalse(self.client.writes)
        self.assertEqual(self.run_guard(confirm=plan["plan_id"])["writes"], 1)
        self.assertEqual(self.client.writes, [{"state": "open", "state_reason": "reopened"}])
        self.assertEqual(self.run_guard()["action"], "skip")
        with self.assertRaises(ValueError):
            self.run_guard(confirm=plan["plan_id"])

    def test_custom_promotion_guard(self):
        self.pull.update(state="closed", merged=True)
        plan = guard(self.client, REPO, 7, policy="code", pr=9,
                     promotion_paths=[{"head": "feat/7", "base": "main"}])
        self.assertEqual(plan["action"], "skip")

    def test_close_only_merged_without_competing_open_pr(self):
        self.pull.update(state="closed", merged=True)
        self.client.other = [dict(self.pull, number=10, state="open", merged=False)]
        self.assertEqual(self.run_guard()["action"], "skip")
        self.client.other = []
        plan = self.run_guard()
        self.run_guard(confirm=plan["plan_id"])
        self.assertEqual(self.client.writes, [{"state": "closed", "state_reason": "completed"}])
        self.assertEqual(self.run_guard()["action"], "skip")

    def test_hidden_multiline_reference_never_closes_issue(self):
        self.pull.update(state="closed", merged=True)
        hidden = (
            "<!-- Closes #7 -->",
            "> Closes #7",
            "```md\nCloses #7\n```",
            "Example ``x ` Closes #7\nmore hidden ``",
        )
        for body in hidden:
            with self.subTest(body=body):
                self.pull["body"] = body
                self.assertEqual(self.run_guard()["action"], "skip")
                self.pull["body"] = "Closes #7"
                self.client.other = [dict(self.pull, number=10, body=body, state="open", merged=False)]
                self.assertEqual(self.run_guard()["action"], "close")
        self.client.other = [dict(self.pull, number=10, body="Closes #7,\n#8", state="open", merged=False)]
        with self.assertRaisesRegex(ValueError, "Ambiguous task reference"):
            self.run_guard()
        self.assertFalse(self.client.writes)

    def test_non_code_and_manual_override(self):
        self.issue.update(labels=[{"name": "gpa:non-code"}])
        self.assertEqual(self.run_guard("non-code")["action"], "skip")
        self.issue["labels"].append({"name": "gpa:done"})
        plan = self.run_guard("non-code")
        self.issue["labels"].append({"name": "GPA:Manual"})
        with self.assertRaises(ValueError):
            self.run_guard("non-code", plan["plan_id"])
        self.assertFalse(self.client.writes)
        self.issue["labels"].pop()
        self.run_guard("non-code", plan["plan_id"])
        self.assertEqual(self.issue["state_reason"], "completed")
        self.assertEqual(self.run_guard()["action"], "skip")

    def test_preserve_other_reasons(self):
        for reason in ("duplicate", None, "not_planned"):
            self.issue.update(state="closed", state_reason=reason)
            self.assertEqual(self.run_guard()["action"], "skip")
        self.issue.update(state="open", state_reason="reopened")
        self.pull.update(state="closed", merged=True)
        self.assertEqual(self.run_guard()["action"], "skip")

    def test_ambiguous_or_missing_reads_never_write(self):
        self.issue.update(state="closed", state_reason="completed")
        for body in ("Closes #7, #8", "Closes example/other#7", "No links", "\x60Closes #7\x60"):
            self.pull["body"] = body
            self.assertEqual(self.run_guard()["action"], "skip")
        self.pull["body"] = "Closes #7"
        self.client.other = [dict(self.pull, number=11, body="Closes #7, #8")]
        with self.assertRaises(ValueError):
            self.run_guard()
        self.issue.pop("state_reason")
        with self.assertRaises(ValueError):
            self.run_guard()
        self.assertFalse(self.client.writes)

    def test_review_append_preserves_body_and_native_link(self):
        self.pull["body"] = "Human text  \r\n"
        self.assertEqual(self.run_guard("backfill")["action"], "skip")
        plan = self.run_guard("backfill", append=True)
        self.assertFalse(self.client.writes)
        self.run_guard("backfill", plan["plan_id"], True)
        self.assertEqual(self.client.writes, [{"body": "Human text  \r\n\n\nCloses #7"}])
        self.assertEqual(self.run_guard("backfill", append=True)["action"], "skip")

    def test_unsupported_or_already_linked(self):
        for body in ("Fixes #7", "Resolves #8", "Closes other/repo#7", "~~~"):
            self.pull["body"] = body
            self.assertEqual(self.run_guard("backfill", append=True)["action"], "skip")
        self.pull["body"] = ""
        self.client.branch = "develop"
        self.assertEqual(self.run_guard("backfill", append=True)["action"], "skip")
        self.client.branch = "main"
        self.client.links = [{"id": "I_7"}]
        self.assertEqual(self.run_guard("backfill", append=True)["action"], "skip")
        self.client.partial = True
        with self.assertRaises(ValueError):
            self.run_guard("backfill", append=True)
        self.pull["head"]["repo"]["full_name"] = "fork/other"
        self.assertEqual(self.run_guard("backfill", append=True)["action"], "skip")
        self.assertFalse(self.client.writes)

    def test_concurrent_body_edit_rejects_append(self):
        self.pull["body"] = "First"
        plan = self.run_guard("backfill", append=True)
        original = self.client.request_json

        def change_after_read(method, url, payload=None):
            result = original(method, url, payload)
            if method == "GET" and url == BASE:
                self.pull["body"] = "Manual edit"
            return result

        self.client.request_json = change_after_read
        with self.assertRaises(ValueError):
            self.run_guard("backfill", plan["plan_id"], True)
        self.assertFalse(self.client.writes)

    def test_no_replay_when_native_link_unverified(self):
        self.pull["body"] = None
        self.client.sync = False
        plan = self.run_guard("backfill", append=True)
        with self.assertRaisesRegex(RuntimeError, "Unverified"):
            self.run_guard("backfill", plan["plan_id"], True)
        self.assertEqual(self.run_guard("backfill", append=True)["action"], "skip")
        self.assertEqual(len(self.client.writes), 1)

    def test_timeout_verified_without_repeat(self):
        self.pull.update(state="closed", merged=True)
        plan = self.run_guard()
        original = self.client.update_issue

        def uncertain(*args):
            original(*args)
            raise TimeoutError()

        self.client.update_issue = uncertain
        self.run_guard(confirm=plan["plan_id"])
        self.assertEqual(len(self.client.writes), 1)

    def test_cli_gates_before_authentication(self):
        parser = argparse.ArgumentParser()
        register_guard(parser.add_subparsers())
        for flag in (["--live"], ["--confirm", "digest"], ["--dry-run", "--confirm", ""]):
            args = parser.parse_args(["guard", "check", "--repo", REPO, "--issue", "7", *flag])
            with patch("project_setup.guard.require_client") as auth, self.assertRaises(ValueError):
                args.func(args)
            auth.assert_not_called()
