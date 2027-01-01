from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_setup.lifecycle import live_event, local_task, task_phase
from project_setup.pr_sync import load_sync_config, sync_parent_relationship
from project_setup.pr_sync_router import apply_routed_pr_sync

ROOT = Path(__file__).resolve().parents[1]
REPO = "example/local"


def pull(n=7, state="review", *, body="Closes #1", head="work", base="develop"):
    return dict(number=n, body=body, head=dict(ref=head, repo=dict(full_name=REPO)),
                base=dict(ref=base, repo=dict(full_name=REPO)), user=dict(login="author"),
                draft=state == "draft", state="open" if state in ("review", "draft") else "closed",
                merged=state == "merged")


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "project_setup.json"
        self.config = json.loads((ROOT / "project_setup.json").read_text(encoding="utf8"))
        self.config["prAutomation"]["sync"] = {"lifecycleVersion": 1}
        self.path.write_text(json.dumps(self.config), encoding="utf8")
        self.client = Mock()
        self.live = {7: pull()}
        self.client.request_json.side_effect = self.http
        self.client.paginated.return_value = []
        self.items = {
            1: dict(number=1, body="", labels=[{"name": "priority:new"}], assignees=[{"login": "bob"}],
                    milestone={"number": 2}),
            7: dict(number=7, labels=[{"name": "priority:manual"}, {"name": "manual"}],
                    milestone={"number": 9}, assignees=[{"login": "bob"}, {"login": "alice"}]),
        }
        self.client.get_issue.side_effect = lambda repo, number: deepcopy(self.items[number])
        self.comments = {}
        self.client.list_issue_comments.side_effect = lambda repo, n: self.comments.get(n, [])
        self.client.create_issue_comment.side_effect = lambda repo, n, body: self.comments.setdefault(n, []).append(
            dict(id=n, body=body))

    def http(self, method, url, *args):
        self.assertEqual(method, "GET")
        return deepcopy(self.live[int(url.split("/")[-1])])

    def route(self, **kwargs):
        return apply_routed_pr_sync(self.client, REPO, {"action": "closed", "pull_request": pull(state="merged")},
                                    config_path=self.path, **kwargs)

    def test_version_is_strict(self):
        for version in (2, True, "1", None):
            self.config["prAutomation"]["sync"]["lifecycleVersion"] = version
            self.path.write_text(json.dumps(self.config), encoding="utf8")
            with self.assertRaises(ValueError):
                load_sync_config(self.path)

    def test_task_phase_precedence_is_independent_of_delivery_order(self):
        for other, expected in [("review", "review"), ("draft", "draft"), ("merged", "merged"), ("closed", "closed")]:
            prs = [pull(8, other), pull(9, "closed"), pull(10, body="Closes #2")]
            for values in (prs, prs[::-1]):
                self.client.paginated.return_value = values
                self.assertEqual(task_phase(self.client, REPO, 1), expected)
        self.client.paginated.return_value = [pull(state="merged"), pull(8, "draft")]
        self.assertEqual(task_phase(self.client, REPO, 1), "draft")

    def test_stale_merge_uses_live_cancellation_and_other_review(self):
        self.live[7] = pull(state="closed")
        self.client.paginated.return_value = [pull(state="merged"), pull(8)]
        with patch("project_setup.pr_sync.sync_project_status", return_value="ok") as task, patch(
            "project_setup.pr_sync_router.sync_pull_request_project_status", return_value="ok"
        ) as pr:
            self.route(project_client=Mock(), project_number=5)
        self.assertEqual(task.call_args.args[4], "In review")
        self.assertEqual(pr.call_args.args[5], "In progress")
        self.client.request_json.assert_called_once()

    def test_second_delivery_preserves_manual_values_without_metadata_writes(self):
        self.route()
        self.route()
        self.client.create_issue_comment.assert_called_once()
        self.client.update_issue_comment.assert_not_called()
        self.client.update_issue.assert_not_called()
        self.assertEqual(self.client.request_json.call_count, 2)

    def test_promotion_merge_and_cancel_keep_separate_links_and_skip_duplicate_writes(self):
        for stage, state in (("merged", "merged"), ("closed", "cancelled"), ("draft", "draft"), ("review", "review")):
            self.live[7] = pull(state=stage, head="Q.A", base="main", body="## Related PRs\n- #8")
            self.live[8] = pull(8, "merged")
            self.items[8] = self.items[1]
            self.comments.clear()
            self.route()
            self.route()
            self.assertIn(f"State: `{state}`", self.comments[8][0]["body"])
            self.assertIn("main-7", self.comments[8][0]["body"])
        self.client.update_issue.assert_not_called()
        self.client.update_issue_comment.assert_not_called()

    def test_qualified_open_review_prevents_premature_closure(self):
        for link in ("example/local#1", "https://github.com/example/local/issues/1",
                     "[#1](https://github.com/example/local/issues/1)"):
            self.client.paginated.return_value = [pull(state="merged"), pull(8, body="Closes " + link)]
            self.assertEqual(task_phase(self.client, REPO, 1), "review")

    def test_task_phase_ignores_hidden_competing_references(self):
        hidden = (
            "<!-- Closes #1 -->",
            "> Closes #1",
            "```md\nCloses #1\n```",
            "    Closes #1",
            "Sample ``x ` Closes #1\nmore hidden ``",
        )
        for body in hidden:
            with self.subTest(body=body):
                self.client.paginated.return_value = [pull(state="merged"), pull(8, body=body)]
                self.assertEqual(task_phase(self.client, REPO, 1), "merged")
                self.assertIsNone(local_task(body, REPO))
        self.client.paginated.return_value = [pull(state="merged"),
                                               pull(8, body="Closes #1,\n#2")]
        with self.assertRaisesRegex(ValueError, "Ambiguous task reference"):
            task_phase(self.client, REPO, 1)

    def test_reject_foreign_ambiguous_and_incomplete_reads(self):
        for body in ("Closes org/repo#1", "Fixes #1, #2", "Closes #1\nFixes #2"):
            with self.assertRaises(ValueError):
                local_task(body)
        with self.assertRaises(ValueError):
            live_event(self.client, REPO, {"workflow_run": {"pull_requests": [pull(), pull(8)]}})
        self.live[7] = pull(head="develop", base="Q.A", body="## Related PRs\n- foreign/repo#9")
        with self.assertRaises(ValueError):
            self.route()
        self.live[7] = pull()
        del self.live[7]["draft"]
        with self.assertRaises(ValueError):
            self.route()
        self.client.create_issue_comment.assert_not_called()

    def test_parent_replay_and_dry_run_do_not_mutate(self):
        self.client.paginated.return_value = [{"id": 17}]
        with patch("project_setup.pr_sync.add_sub_issue") as add:
            sync_parent_relationship(self.client, REPO, dict(number=1, id=17, body="Parent story: US-1 (#4)"),
                                     load_sync_config(self.path))
            add.assert_not_called()
        self.client.paginated.return_value = []
        self.items[7].update(labels=[], milestone=None, assignees=[])
        self.route(dry_run=True)
        self.client.create_issue_comment.assert_not_called()
        self.client.update_issue.assert_not_called()
        self.client.request_json.assert_called_once()
