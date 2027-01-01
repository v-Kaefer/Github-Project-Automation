from __future__ import annotations

import unittest
from unittest.mock import Mock

from project_setup.github import GitHubClient
from project_setup.linked_branch import create_linked_branch, ensure_linked_pull_request, manually_linked_pr_numbers


class LinkedBranchTests(unittest.TestCase):
    def test_create_linked_branch_uses_issue_repository_name_and_base_oid(self):
        client = Mock(spec=GitHubClient)
        client.get_issue.return_value = {"number": 72, "node_id": "I_issue"}
        client.request_json.side_effect = [
            {"node_id": "R_repo"},
            {"commit": {"sha": "abc123"}},
        ]
        client.graphql.return_value = {
            "createLinkedBranch": {
                "issue": {"id": "I_issue", "number": 72},
                "linkedBranch": {"id": "LB_1", "ref": {"name": "feat/issue-72"}},
            }
        }

        result = create_linked_branch(
            client,
            "owner/repo",
            72,
            "feat/issue-72",
            base_ref="develop",
        )

        self.assertEqual(result["linkedBranch"]["ref"]["name"], "feat/issue-72")
        mutation, variables = client.graphql.call_args.args
        self.assertIn("createLinkedBranch", mutation)
        self.assertEqual(
            variables,
            {
                "issue": "I_issue",
                "repository": "R_repo",
                "name": "feat/issue-72",
                "oid": "abc123",
            },
        )
        self.assertIn("branches/develop", client.request_json.call_args_list[1].args[1])

    def test_dry_run_does_not_touch_github(self):
        client = Mock(spec=GitHubClient)
        result = create_linked_branch(
            client,
            "owner/repo",
            72,
            "fix/issue-72",
            base_ref="develop",
            dry_run=True,
        )
        self.assertEqual(result["linkedBranch"]["ref"]["name"], "fix/issue-72")
        client.get_issue.assert_not_called()
        client.request_json.assert_not_called()
        client.graphql.assert_not_called()

    def test_manual_development_query_returns_linked_pr_numbers(self):
        client = Mock(spec=GitHubClient)
        client.graphql.return_value = {
            "repository": {
                "issue": {
                    "closedByPullRequestsReferences": {
                        "nodes": [{"number": 81}, {"number": 82}]
                    }
                }
            }
        }
        self.assertEqual(manually_linked_pr_numbers(client, "owner/repo", 72), [81, 82])
        query, variables = client.graphql.call_args.args
        self.assertIn("userLinkedOnly:true", query)
        self.assertEqual(variables["number"], 72)


    def verified_context(self):
        client = Mock(spec=GitHubClient)
        client.get_issue.return_value = {"number": 72, "state": "open", "node_id": "I", "repository_url": "https://api.github.com/repos/owner/repo"}
        client.request_json.return_value = {"number": 81, "state": "open", "node_id": "P", "head": {"ref": "feat/test", "repo": {"full_name": "owner/repo"}}, "base": {"ref": "develop", "repo": {"full_name": "owner/repo"}}}
        def conn(nodes):
            return {"nodes": nodes, "totalCount": len(nodes), "pageInfo": {"hasNextPage": False}}
        branch = {"repository": {"issue": {"linkedBranches": conn([{"id": "L", "ref": {"name": "feat/test", "repository": {"nameWithOwner": "owner/repo"}}}])}}}
        empty = {"node": {"closingIssuesReferences": conn([])}}
        linked = {"node": {"closingIssuesReferences": conn([{"id": "I"}])}}
        return client, branch, empty, linked

    def test_explicit_link_for_verified_native_branch(self):
        client, branch, empty, linked = self.verified_context()
        client.graphql.side_effect = [branch, empty, {"addCloseIssueReferences": {"issue": {"id": "I", "number": 72}}}, linked]
        self.assertTrue(ensure_linked_pull_request(client, "owner/repo", 72, 81, "feat/test"))
        self.assertIn("addCloseIssueReferences", client.graphql.call_args_list[2].args[0])
        self.assertEqual(client.graphql.call_args_list[2].args[1], {"issue": "I", "pull": ["P"]})

    def test_existing_link_is_noop_and_foreign_head_rejected(self):
        client, branch, _, linked = self.verified_context()
        client.graphql.side_effect = [branch, linked]
        self.assertFalse(ensure_linked_pull_request(client, "owner/repo", 72, 81, "feat/test"))
        self.assertEqual(client.graphql.call_count, 2)
        client.reset_mock()
        client.request_json.return_value["head"]["repo"]["full_name"] = "foreign/repo"
        with self.assertRaisesRegex(ValueError, "same-repository"):
            ensure_linked_pull_request(client, "owner/repo", 72, 81, "feat/test")
        client.graphql.assert_not_called()

    def test_dry_run_and_unverified_branch_deny_mutation(self):
        client, branch, _, _ = self.verified_context()
        self.assertFalse(ensure_linked_pull_request(client, "owner/repo", 72, 81, "feat/test", dry_run=True))
        client.get_issue.assert_not_called()
        branch["repository"]["issue"]["linkedBranches"]["nodes"][0]["ref"]["name"] = "feat/another"
        client.graphql.return_value = branch
        with self.assertRaisesRegex(ValueError, "uniquely verified"):
            ensure_linked_pull_request(client, "owner/repo", 72, 81, "feat/test")
        self.assertEqual(client.graphql.call_count, 1)


if __name__ == "__main__":
    unittest.main()
