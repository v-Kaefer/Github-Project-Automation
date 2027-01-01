import argparse
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from project_setup.cross_repo import (
    canonical_repo, plan_cross_repo, references, register_cross_repo, sync_cross_repo, validate_cross_repo,
)
from project_setup.github import API_BASE

TARGET = "team/code"
SOURCE = "team/tasks"
BASE = f"{API_BASE}/repos/{TARGET}"
ROUTE = {"source": SOURCE, "target": TARGET, "labels": ["bug"], "assignees": ["dev"],
         "milestones": {"team/tasks#2": "team/code#7"}}
CONFIG = {"schemaVersion": 1, "prAutomation": {"crossRepo": {"enabled": True, "routes": [ROUTE]}}}


class Sandbox:
    def __init__(self):
        self.pr = {"number": 3, "node_id": "PR1", "body": "Closes Team/Tasks#3", "state": "open",
                   "head": {"repo": {"full_name": TARGET}, "sha": "rev"},
                   "base": {"repo": {"full_name": TARGET}}, "milestone": None,
                   "labels": [{"name": "manual"}], "assignees": [{"login": "reviewer"}]}
        self.task = {"number": 3, "node_id": "ISSUE1", "repository_url": f"{API_BASE}/repos/{SOURCE}",
                     "milestone": {"number": 2}, "labels": [{"name": "bug"}, {"name": "private"}],
                     "assignees": [{"login": "Dev"}, {"login": "blocked"}]}
        self.writes = []
        self.reads = 0
        self.timeout = False
        self.move_head = False

    def get_issue(self, repo, number):
        assert (repo, number) == (SOURCE, 3)
        self.reads += 1
        return deepcopy(self.task)

    def paginated(self, url):
        return {f"{BASE}/labels": [{"name": "BUG"}], f"{BASE}/assignees": [{"login": "Dev"}]}[url]

    def request_json(self, method, url, payload=None):
        if method == "GET":
            if self.move_head and self.reads:
                self.pr["head"]["sha"] = "new"
            return deepcopy({f"{BASE}/pulls/3": self.pr,
                             f"{BASE}/milestones/7": {"state": "open", "number": 7}}[url])
        self.writes.append((method, url, payload))
        if method == "PATCH":
            assert url == f"{BASE}/issues/3" and payload == {"milestone": 7}
            self.pr["milestone"] = {"number": 7}
        else:
            assert method == "POST"
            key = url.rsplit("/", 1)[-1]
            assert url == f"{BASE}/issues/3/{key}"
            name = {"assignees": "login", "labels": "name"}[key]
            self.pr[key].extend({name: n} for n in payload[key])
        if self.timeout:
            raise TimeoutError()
        return {}


class CrossRepoTests(unittest.TestCase):
    def setUp(self):
        self.api = Sandbox()

    def sync(self, **kwargs):
        return sync_cross_repo(self.api, CONFIG, TARGET, 3, **kwargs)

    def test_closing_references_full_identity_and_markdown(self):
        raw = """- Closes: [task](https://github.com/Team/Tasks/issues/3)
Fixes TEAM/TASKS#3
Resolves **#3**
## Related PRs
- #50
"""
        self.assertEqual(references(raw, "Team/Code"), [(SOURCE, 3), (TARGET, 3)])
        self.assertEqual(references("Fixes #3, team/tasks#3 and #4", TARGET), [(TARGET, 3), (SOURCE, 3), (TARGET, 4)])
        self.assertEqual(references("Fixed <https://github.com/Team/Tasks/issues/15>", TARGET), [(SOURCE, 15)])

    def test_malformed_hidden_and_deceptive_references(self):
        for body in ("<!-- Closes #1 -->", "> Closes #1", "`Closes #1`", "~~~\nFixes #1\n~~~",
                     "Closes https://github.com.evil/a/b/issues/7", "Fixes a/b#4evil",
                     "Fixes https://github.com/a/b/pull/7", "Fixes https://evil/a/b/issues/7",
                     "Closes team/tasks#3,\n#4", "Fixes team/tasks#3 and\nteam/other#12",
                     "Closes [#3](https://github.com/team/tasks/issues/3)",
                     "Closes [#2](https://github.com/team/tasks/issues/3)", "[Fixes #5](https://evil/)"):
            with self.subTest(body=body):
                self.assertEqual(references(body, TARGET), [])
        for bad in ("team/..", "a/b/c", "team/K", "team/code?foo"):
            with self.assertRaises(ValueError):
                canonical_repo(bad)

    def test_multiline_code_span_never_plans_cross_repo_metadata(self):
        factory = Mock()
        hidden = (
            "Example: ``sample ` Closes team/tasks#3\nmore hidden text ``",
            "Example: ``sample\nCloses team/tasks#3\n``",
            "Example: `sample `` Closes team/tasks#3 `",
        )
        self.assertEqual(references("Example ```unmatched\n```\nCloses team/tasks#3\n```", TARGET), [])
        for body in hidden:
            with self.subTest(body=body):
                self.assertEqual(references(body, TARGET), [])
                self.api.pr["body"] = body
                self.assertEqual(self.sync(source_client=factory)["status"], "skipped")
                factory.assert_not_called()
                self.assertEqual(self.api.writes, [])
                self.assertEqual(references(body + "\nCloses team/tasks#3", TARGET),
                                 [(SOURCE, 3)])

    def test_opt_in_and_route_integrity(self):
        api = Mock()
        self.assertEqual(plan_cross_repo(api, {}, TARGET, 3)["status"], "skipped")
        self.assertFalse(api.mock_calls)
        for route in ({**ROUTE, "target": SOURCE}, {**ROUTE, "milestones": {"team/tasks#2": "other/repo#7"}},
                      {**ROUTE, "assignees": True}, {**ROUTE, "labels": ["bug", "BUG"]}, {**ROUTE, "wildcard": True}):
            with self.assertRaises(ValueError):
                validate_cross_repo({"enabled": True, "routes": [route]})
        with self.assertRaises(ValueError):
            validate_cross_repo({"enabled": True, "routes": [ROUTE, ROUTE]})

    def test_untrusted_ambiguous_or_wrong_direction_never_reads_source(self):
        factory = Mock()
        for body in ["Closes #3", "Closes other/tasks#3", "Closes team/tasks#3, #4", "Related #3"]:
            self.api.pr["body"] = body
            self.assertEqual(self.sync(source_client=factory)["status"], "skipped")
        self.api.pr.update(body="Fixes team/tasks#3", head={"repo": {"full_name": "fork/code"}, "sha": "x"})
        self.assertEqual(self.sync(source_client=factory)["status"], "skipped")
        factory.assert_not_called()
        self.assertEqual(self.api.writes, [])

    def test_dry_run_then_timeout_then_zero_second_writes(self):
        plan = self.sync()
        self.assertEqual(plan["changes"], {"labels": ["bug"], "assignees": ["dev"], "milestone": 7})
        self.assertEqual(self.api.writes, [])
        self.api.timeout = True
        self.assertEqual(self.sync(live=True, confirm=plan["planId"])["status"], "applied")
        self.assertEqual(self.sync(live=True, confirm=plan["planId"])["status"], "unchanged")
        self.assertEqual(len(self.api.writes), 3)
        self.assertEqual(self.api.pr["labels"], [{"name": "manual"}, {"name": "bug"}])
        self.assertEqual(self.api.pr["assignees"], [{"login": "reviewer"}, {"login": "dev"}])

    def test_stale_plan_and_mid_run_head_change_stop_before_write(self):
        first = self.sync()
        self.api.pr["labels"].append({"name": "human"})
        with self.assertRaises(ValueError):
            self.sync(live=True, confirm=first["planId"])
        plan = self.sync()
        self.api.reads = 0
        self.api.move_head = True
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.sync(live=True, confirm=plan["planId"])
        self.assertEqual(self.api.writes, [])

    def test_manual_milestone_unmapped_source_and_missing_label(self):
        self.api.pr["milestone"] = {"number": 88}
        self.assertNotIn("milestone", self.sync()["changes"])
        self.api.pr["milestone"] = None
        self.api.task["milestone"] = {"number": 7}
        self.assertNotIn("milestone", self.sync()["changes"])
        self.api.paginated = Mock(return_value=[])
        self.assertEqual(self.sync()["status"], "skipped")
        self.assertEqual(self.api.writes, [])

    def test_partial_deleted_or_redirected_task_never_used(self):
        for override in ({"labels": None}, {"repository_url": BASE}, {"number": 4}):
            self.api = Sandbox()
            self.api.task.update(override)
            with self.assertRaises(RuntimeError):
                self.sync()
        self.api.task["pull_request"] = {}
        self.assertEqual(self.sync()["status"], "skipped")

    @patch("project_setup.cross_repo.require_client")
    def test_cli_confirmation_pair_and_disabled_without_auth(self, auth):
        parser = argparse.ArgumentParser()
        register_cross_repo(parser.add_subparsers())
        argv = ["cross-repo", "sync", "--repo", TARGET, "--pr-number", "3"]
        args = parser.parse_args(argv + ["--live"])
        with self.assertRaises(ValueError):
            args.func(args)
        with patch("project_setup.cross_repo.load_manifest", return_value={}):
            args = parser.parse_args(argv)
            self.assertEqual(args.func(args), 0)
        auth.assert_not_called()
