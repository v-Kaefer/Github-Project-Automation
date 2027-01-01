from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from project_setup.rulesets import apply_rulesets, plan_rulesets


class _Client:
    def __init__(self):
        self.requests: list[tuple[str, str, object]] = []
        self.rulesets: list[dict] = []
        self.details: dict[int, dict] = {}

    def paginated(self, url):
        self.requests.append(("GET", url, None))
        return self.rulesets

    def request_json(self, method, url, payload=None):
        self.requests.append((method, url, payload))
        if url.endswith("/teams/reviewers"):
            return {"id": 42}
        if url.endswith("/rulesets") and method == "GET":
            return self.rulesets
        if "/rulesets/" in url and method == "GET":
            return self.details.get(int(url.rsplit("/", 1)[1]), self.rulesets[0])
        if method == "POST":
            return {}
        if method == "PUT":
            return {}
        raise AssertionError((method, url, payload))


class RulesetTests(unittest.TestCase):
    def manifest(self) -> tuple[tempfile.TemporaryDirectory, Path]:
        directory = tempfile.TemporaryDirectory()
        path = Path(directory.name) / "rulesets.json"
        path.write_text(json.dumps({"rulesets": [{
            "name": "GPA: main", "refName": {"include": ["refs/heads/main"]},
            "rules": [{"type": "non_fast_forward"}],
            "bypassActors": [{"type": "team", "slug": "reviewers"}],
        }]}), encoding="utf-8")
        return directory, path

    def existing(self):
        return {"name": "GPA: main", "id": 7, "target": "branch", "source_type": "Repository",
                "source": "owner/repo", "enforcement": "active", "conditions": {}, "rules": [], "bypass_actors": []}

    def test_update_confirmation_expires_after_manual_edit(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        client = _Client()
        client.rulesets = [self.existing()]
        previous, _ = plan_rulesets(client, "owner/repo", str(path))
        client.rulesets[0]["enforcement"] = "disabled"
        with self.assertRaisesRegex(ValueError, "require --confirm"):
            apply_rulesets(client, "owner/repo", str(path), previous)
        self.assertTrue(all(m == "GET" for m, _, _ in client.requests))

    def test_incomplete_or_ambiguous_rulesets_block_plans(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        hidden = self.existing()
        del hidden["bypass_actors"]
        for entries in ([hidden], [self.existing()] * 2, [dict(self.existing(), source_type="Organization")],
                        [dict(self.existing(), target="tag")], [dict(self.existing(), source="other/repo")]):
            client = _Client()
            client.rulesets = entries
            with self.assertRaises(ValueError):
                plan_rulesets(client, "owner/repo", str(path))

    def test_summary_omitting_target_requires_verified_branch_detail(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        client = _Client()
        summary = self.existing()
        del summary["target"]
        client.rulesets = [summary]
        client.details[7] = self.existing()
        self.assertEqual(plan_rulesets(client, "owner/repo", str(path))[1][0][0], "update")
        for target in (None, "tag", "push"):
            with self.subTest(target=target):
                detail = self.existing()
                if target is None:
                    del detail["target"]
                else:
                    detail["target"] = target
                client.details[7] = detail
                with self.assertRaises(ValueError):
                    plan_rulesets(client, "owner/repo", str(path))

    def test_only_unrestricted_server_merge_methods_converge_if_omitted(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        manifest = json.loads(path.read_text(encoding="utf8"))
        rule = {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}
        manifest["rulesets"][0]["rules"] = [rule]
        path.write_text(json.dumps(manifest), encoding="utf8")
        client = _Client()
        # Construct a separate API response fixture rather than copying the
        # outgoing plan. GitHub returns all available merge methods here.
        full = {"id": 7, "name": "GPA: main", "source_type": "Repository",
                "source": "owner/repo", "target": "branch", "enforcement": "active",
                "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
                "bypass_actors": [{"actor_id": 42, "actor_type": "Team", "bypass_mode": "pull_request"}],
                "rules": [{"type": "pull_request", "parameters": {
                    "required_approving_review_count": 1,
                    "allowed_merge_methods": ["squash", "rebase", "merge"]}}]}
        client.rulesets = [self.existing()]
        client.details[7] = full
        initial, actions = plan_rulesets(client, "owner/repo", str(path))
        self.assertEqual(actions[0][0], "unchanged")
        apply_rulesets(client, "owner/repo", str(path), initial)
        self.assertTrue(all(method == "GET" for method, _, _ in client.requests))
        params = full["rules"][0]["parameters"]
        params["allowed_merge_methods"] = ["squash"]
        restricted, actions = plan_rulesets(client, "owner/repo", str(path))
        self.assertEqual(actions[0][0], "update")
        self.assertNotEqual(initial, restricted)
        # Explicitly desired restrictions match exactly, independently of order.
        rule["parameters"]["allowed_merge_methods"] = ["squash"]
        path.write_text(json.dumps(manifest), encoding="utf8")
        self.assertEqual(plan_rulesets(client, "owner/repo", str(path))[1][0][0], "unchanged")
        params["allowed_merge_methods"] = ["merge", "squash", "rebase"]
        self.assertEqual(plan_rulesets(client, "owner/repo", str(path))[1][0][0], "update")
        del params["allowed_merge_methods"]
        rule["parameters"]["allowed_merge_methods"] = ["merge", "squash", "rebase"]
        path.write_text(json.dumps(manifest), encoding="utf8")
        self.assertEqual(plan_rulesets(client, "owner/repo", str(path))[1][0][0], "update")

    def test_second_page_match_avoids_creation(self):
        from unittest.mock import patch
        from project_setup.github import GitHubClient
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        client = GitHubClient("")
        page = [{"name": str(i), "id": i} for i in range(100)]
        with patch.object(client, "request_json", side_effect=[{"id": 42}, page, [self.existing()], self.existing()]) as api:
            _, actions = plan_rulesets(client, "owner/repo", str(path))
        self.assertIn("includes_parents=false&per_page=100&page=2", api.call_args_list[2].args[1])
        self.assertEqual(actions[0][0], "update")

    def test_cli_requires_live_and_confirmation_before_authentication(self):
        from unittest.mock import patch
        from project_setup.cli import main
        for flags in ([], ["--live"], ["--confirm", "123456789012"]):
            with patch("project_setup.cli.require_client") as auth, self.assertRaises(SystemExit):
                main(["rulesets", "apply", "--repo", "owner/repo", *flags])
            auth.assert_not_called()

    def test_unchanged_second_plan_makes_no_writes(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        client = _Client()
        _, actions = plan_rulesets(client, "owner/repo", str(path))
        client.rulesets = [{**self.existing(), **actions[0][1]}]
        plan, unchanged = plan_rulesets(client, "owner/repo", str(path))
        self.assertEqual(unchanged[0][0], "unchanged")
        apply_rulesets(client, "owner/repo", str(path), plan)
        self.assertTrue(all(method == "GET" for method, _, _ in client.requests))

    def test_rulesets_workflow_is_separate_and_default_branch_only(self):
        text = (Path(__file__).resolve().parents[1] / ".github/workflows/rulesets.yml").read_text(encoding="utf8")
        self.assertIn("secrets.GPA_RULESETS_APP_PRIVATE_KEY", text)
        self.assertNotIn("PROJECT_SETUP_PAT", text)
        self.assertLess(text.index('refs/heads/$DEFAULT_BRANCH'), text.index("actions/checkout"))
        self.assertNotIn("${{ inputs.", text.split("run: |")[-1])
        self.assertIn('--confirm "$RULESETS_CONFIRMATION"', text)

    def test_plan_is_read_only_and_resolves_team_slug(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        client = _Client()
        plan_id, actions = plan_rulesets(client, "owner/repo", str(path))
        self.assertEqual(len(plan_id), 12)
        self.assertEqual(actions[0][0], "create")
        self.assertFalse(any(method in {"POST", "PUT"} for method, _, _ in client.requests))

    def test_apply_requires_matching_plan_id_and_never_deletes(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        client = _Client()
        plan_id, _ = plan_rulesets(client, "owner/repo", str(path))
        apply_rulesets(client, "owner/repo", str(path), plan_id)
        self.assertTrue(any(method == "POST" for method, _, _ in client.requests))
        self.assertFalse(any(method == "DELETE" for method, _, _ in client.requests))

    def test_apply_rejects_stale_or_missing_confirmation(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(ValueError, "require --confirm"):
            apply_rulesets(_Client(), "owner/repo", str(path), "wrong")

    def test_plan_id_differs_across_repositories(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        plan_a, _ = plan_rulesets(_Client(), "owner/repo-a", str(path))
        plan_b, _ = plan_rulesets(_Client(), "owner/repo-b", str(path))
        self.assertNotEqual(plan_a, plan_b)

    def test_plan_id_differs_when_create_becomes_update(self):
        directory, path = self.manifest()
        self.addCleanup(directory.cleanup)
        create_plan, _ = plan_rulesets(_Client(), "owner/repo", str(path))
        drifted = _Client()
        drifted.rulesets = [self.existing()]
        update_plan, actions = plan_rulesets(drifted, "owner/repo", str(path))
        self.assertEqual(actions[0][0], "update")
        self.assertNotEqual(create_plan, update_plan)


if __name__ == "__main__":
    unittest.main()
