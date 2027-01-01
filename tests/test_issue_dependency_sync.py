from copy import deepcopy
import unittest

from project_setup.dependencies import reconcile, managed_block, BLOCKED
from project_setup.github import API_BASE

REPO = "example/ope"


def item(number, repo=REPO, state="open", reason=None, labels=None, body="Human scope.\nDo not replace."):
    return {"number": number, "id": number + (1000 if repo != REPO else 0), "node_id": f"{repo}:{number}",
            "repository_url": f"{API_BASE}/repos/{repo}", "state": state, "state_reason": reason,
            "labels": [{"name": label} for label in (labels if labels is not None else ["status:backlog", "type:task"])],
            "body": body, "updated_at": "2027-01-01T00:00:00Z"}


class Client:
    def __init__(self):
        self.items = {(REPO, 1): item(1), (REPO, 2): item(2)}
        self.links = {(REPO, 2): [(REPO, 1)]}
        self.writes = []
        self.reads = []
        self.incomplete = False

    def get_issue(self, repo, number):
        self.reads.append((repo, number))
        row = deepcopy(self.items[(repo, number)])
        row["issue_dependencies_summary"] = {"total_blocked_by": len(self.links.get((repo, number), [])),
            "total_blocking": sum((repo, number) in links for links in self.links.values())}
        return row

    def paginated(self, url):
        repo_pattern, _, suffix = url.removeprefix(API_BASE + "/repos/").partition("/issues")
        if suffix == "?state=open":
            return [self.get_issue(repo, n) for (repo, n), row in self.items.items()
                    if repo == repo_pattern and row["state"] == "open"]
        _, number, _, relation = suffix.split("/")
        key = (repo_pattern, int(number))
        keys = self.links.get(key, []) if relation == "blocked_by" else [k for k, deps in self.links.items() if key in deps]
        if self.incomplete:
            return []
        return [self.get_issue(repo, num) for repo, num in keys]

    def request_json(self, method, url):
        assert method == "GET" and url.endswith("status%3Ablocked")
        return {"name": BLOCKED}

    def update_issue(self, repo, number, data):
        self.writes.append((repo, number, deepcopy(data)))
        row = self.items[(repo, number)]
        if "body" in data:
            row["body"] = data["body"]
        if "labels" in data:
            row["labels"] = [{"name": label} for label in data["labels"]]
        row["updated_at"] += "1"
        return self.get_issue(repo, number)


class DependencySyncTests(unittest.TestCase):
    def setUp(self):
        self.client = Client()

    def apply(self, number=2, **kwargs):
        preview = reconcile(self.client, REPO, issue=number, **kwargs)
        return reconcile(self.client, REPO, issue=number, confirm=preview["plan_id"], **kwargs)

    def test_block_restore_reopen_and_noop_preserve_human_data(self):
        c = self.client
        body = c.items[(REPO, 2)]["body"]
        preview = reconcile(c, REPO, issue=2)
        self.assertEqual(preview["issues"][0]["blockers"], ["#1"])
        self.assertEqual(c.writes, [])
        self.assertEqual(self.apply()["writes"], 1)
        row = c.items[(REPO, 2)]
        self.assertEqual({l["name"] for l in row["labels"]}, {"type:task", BLOCKED})
        self.assertTrue(row["body"].startswith(body))
        self.assertIn("#1 — pending", row["body"])
        self.assertEqual(managed_block(row["body"])[1], {"owned": True, "prior": "status:backlog"})
        self.assertEqual(self.apply()["writes"], 0)
        c.items[(REPO, 1)].update(state="closed", state_reason="not_planned")
        self.assertEqual(self.apply()["writes"], 0)
        c.items[(REPO, 1)].update(state_reason="completed")
        self.assertEqual(self.apply()["writes"], 1)
        self.assertIn("status:backlog", {l["name"] for l in row["labels"]})
        self.assertIn("#1 — completed", row["body"])
        c.items[(REPO, 1)].update(state="open", state_reason="reopened")
        self.assertEqual(self.apply(1, include_dependents=True)["writes"], 1)
        self.assertIn(BLOCKED, {l["name"] for l in row["labels"]})
        c.links[(REPO, 2)] = []
        self.assertEqual(self.apply()["writes"], 1)
        self.assertEqual(row["body"], body)

    def test_manual_blocked_not_removed_and_manual_override(self):
        c = self.client
        c.items[(REPO, 2)]["labels"] = [{"name": BLOCKED}]
        self.apply()
        self.assertFalse(managed_block(c.items[(REPO, 2)]["body"])[1]["owned"])
        c.items[(REPO, 1)].update(state="closed", state_reason="completed")
        self.apply()
        self.assertEqual(c.items[(REPO, 2)]["labels"], [{"name": BLOCKED}])
        c.items[(REPO, 2)]["labels"].append({"name": "gpa:manual"})
        before = len(c.writes)
        self.assertEqual(self.apply()["writes"], 0)
        self.assertEqual(len(c.writes), before)

    def test_stale_plan_and_incomplete_list_fail_before_writes(self):
        c = self.client
        preview = reconcile(c, REPO, issue=2)
        c.items[(REPO, 1)].update(state="closed", state_reason="completed")
        with self.assertRaisesRegex(ValueError, "fresh dependency plan"):
            reconcile(c, REPO, issue=2, confirm=preview["plan_id"])
        c.incomplete = True
        with self.assertRaisesRegex(ValueError, "incomplete or changed"):
            reconcile(c, REPO, issue=2)
        self.assertEqual(c.writes, [])

    def test_cross_repo_reference_and_local_dependents_only(self):
        c = self.client
        other = "example/api"
        c.items[(other, 3)] = item(3, repo=other)
        c.links[(REPO, 2)] = [(other, 3)]
        preview = reconcile(c, REPO, issue=2)
        self.assertEqual(preview["issues"][0]["blockers"], ["example/api#3"])
        self.apply()
        self.assertIn("example/api#3", c.items[(REPO, 2)]["body"])
        c.items[(REPO, 1)].update(state="closed", state_reason="completed")
        c.links[(other, 3)] = [(REPO, 1)]
        self.assertEqual(self.apply(1, include_dependents=True)["writes"], 0)
        self.assertTrue(all(repo == REPO for repo, _, _ in c.writes))

    def test_all_skips_unrelated_issues_and_ambiguous_status_blocks_apply(self):
        c = self.client
        c.items[(REPO, 3)] = item(3)
        c.items[(REPO, 2)]["labels"].append({"name": "status:ready"})
        report = reconcile(c, REPO, all_issues=True)
        self.assertEqual([r["issue"] for r in report["issues"]], [2])
        self.assertEqual(report["conflicts"], 1)
        with self.assertRaises(ValueError):
            reconcile(c, REPO, all_issues=True, confirm=report["plan_id"])
        self.assertEqual(c.writes, [])

    def test_workflow_only_default_branch_opt_in_and_confirmed_plan(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/issue-dependencies.yml").read_text(encoding="utf-8")
        self.assertIn("GPA_DEPENDENCY_SYNC_ENABLED == 'true'", workflow)
        self.assertIn("github.event.repository.default_branch", workflow)
        self.assertIn("permissions:\n", workflow)
        self.assertIn("issues: write", workflow)
        self.assertNotIn("pull_request_target:", workflow)
        self.assertIn('--live --confirm "$plan_id"', workflow)
        self.assertIn("--include-dependents", workflow)
        self.assertIn("schedule:", workflow)
