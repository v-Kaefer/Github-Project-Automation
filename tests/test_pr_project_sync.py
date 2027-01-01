from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_setup.github import GitHubClient
from project_setup.pr_project_sync import list_project_content_items, sync_pull_request_project_status
from project_setup.pr_sync import PullRequestContext, sync_project_status
from project_setup.project_lookup import list_owner_projects, resolve_project_number
from project_setup.promotion_sync import sync_promotion_project_status


class PullRequestProjectSyncTests(unittest.TestCase):
    def context(self) -> PullRequestContext:
        return PullRequestContext(
            number=73,
            action="synchronize",
            body="Closes #72",
            base_ref="develop",
            head_ref="feat/issue-72",
            head_repo="owner/repo",
            author="alice",
            draft=False,
            merged=False,
        )

    def test_membership_keeps_readable_pr_and_skips_confirmed_redacted_item(self):
        client = Mock(spec=GitHubClient)
        rows = [
            {"id": "redacted", "type": "REDACTED", "content": None},
            {"id": "pr-item", "type": "PULL_REQUEST",
             "content": {"__typename": "PullRequest", "id": "PR_node"}},
        ]
        client.graphql.return_value = {"node": {"items": {"nodes": rows,
                                        "pageInfo": {"hasNextPage": False}}}}
        self.assertEqual(list_project_content_items(client, "project-id"), {"PR_node": "pr-item"})
        self.assertIn("type", client.graphql.call_args.args[0])
        for invalid in (
            {"id": "missing", "type": "PULL_REQUEST", "content": None},
            {"id": "missing", "content": None},
            {"id": "conflicting", "type": "REDACTED",
             "content": {"__typename": "PullRequest", "id": "OTHER"}},
            {"id": "duplicate", "type": "PULL_REQUEST",
             "content": {"__typename": "PullRequest", "id": "PR_node"}},
        ):
            with self.subTest(invalid=invalid):
                client.graphql.return_value["node"]["items"]["nodes"] = rows + [invalid]
                with self.assertRaisesRegex(RuntimeError, "Incomplete or ambiguous"):
                    list_project_content_items(client, "project-id")

    def test_pr_itself_is_added_to_project_and_statused(self):
        client = Mock(spec=GitHubClient)
        config = {"syncProject": True, "projectStatusField": "Status"}
        status_field = {
            "id": "status-field",
            "name": "Status",
            "options": [{"id": "review-option", "name": "In review"}],
        }
        with (
            patch("project_setup.pr_project_sync.find_project", return_value={"id": "project-id"}),
            patch("project_setup.pr_project_sync.list_project_fields", return_value=[status_field]),
            patch("project_setup.pr_project_sync.list_project_content_items", return_value={}),
            patch("project_setup.pr_project_sync.add_issue_to_project", return_value="item-id") as add_item,
            patch("project_setup.pr_project_sync.update_single_select") as update_status,
        ):
            note = sync_pull_request_project_status(
                client,
                "owner/repo",
                self.context(),
                {"number": 73, "node_id": "PR_node"},
                6,
                "In review",
                config,
                owner="owner",
            )

        add_item.assert_called_once_with(client, "project-id", "PR_node")
        update_status.assert_called_once_with(
            client,
            "project-id",
            "item-id",
            "status-field",
            "review-option",
        )
        self.assertIn("PR #73", note)

    def test_existing_project_item_is_idempotent(self):
        client = Mock(spec=GitHubClient)
        client.graphql.return_value = {"node": {"id": "existing-item", "isArchived": False, "fieldValueByName": {
            "field": {"id": "status-field"}, "optionId": "review-option",
        }}}
        status_field = {
            "id": "status-field",
            "name": "Status",
            "options": [{"id": "review-option", "name": "In review"}],
        }
        with (
            patch("project_setup.pr_project_sync.find_project", return_value={"id": "project-id"}),
            patch("project_setup.pr_project_sync.list_project_fields", return_value=[status_field]),
            patch("project_setup.pr_project_sync.list_project_content_items", return_value={"PR_node": "existing-item"}),
            patch("project_setup.pr_project_sync.add_issue_to_project") as add_item,
            patch("project_setup.pr_project_sync.update_single_select") as update_status,
        ):
            sync_pull_request_project_status(
                client,
                "owner/repo",
                self.context(),
                {"number": 73, "node_id": "PR_node"},
                6,
                "In review",
                {"syncProject": True, "projectStatusField": "Status"},
                owner="owner",
            )
        add_item.assert_not_called()
        update_status.assert_not_called()

    def test_repeated_status_events_write_once_for_task_pr_and_promotion(self):
        for sync in (sync_project_status, sync_pull_request_project_status, sync_promotion_project_status):
            client = Mock(spec=GitHubClient)
            value = {"field": {"id": "F"}, "optionId": "OLD"}
            client.graphql.return_value = {"node": {"id": "I", "isArchived": False, "fieldValueByName": value}}
            field = {"id": "F", "name": "Status", "options": [{"id": "R", "name": "In review"}]}
            task = sync is sync_project_status
            prefix = "project_setup.pr_sync." if task else "project_setup.pr_project_sync."
            def write(*args):
                value["optionId"] = args[-1]
            with (
                self.subTest(sync=sync.__name__),
                patch(prefix + "find_project", return_value={"id": "P"}),
                patch(prefix + "list_project_fields", return_value=[field]),
                patch(prefix + ("list_project_items" if task else "list_project_content_items"), return_value={"N": "I"}),
                patch(prefix + "update_single_select", side_effect=write) as update,
            ):
                args = [client, "owner/repo", *([] if task else [self.context()]), {"number": 73, "node_id": "N"},
                        6, "In review", {"syncProject": True}]
                self.assertEqual(sync(*args), sync(*args))
                update.assert_called_once_with(client, "P", "I", "F", "R")
                del client.graphql.return_value["node"]["fieldValueByName"]
                with self.assertRaises(RuntimeError):
                    sync(*args)
                self.assertEqual(update.call_count, 1)

    @patch.dict("os.environ", {"PROJECT_SETUP_OWNER_TYPE": ""})
    def test_dry_run_notes_only_describe_the_plan(self):
        field = {"id": "F", "name": "Status", "options": [{"id": "R", "name": "In review"}]}
        for sync in (sync_pull_request_project_status, sync_promotion_project_status, sync_project_status):
            with self.subTest(sync=sync.__name__):
                client = Mock(spec=GitHubClient)
                client.request_json.return_value = {"type": "Organization"}
                client.graphql.side_effect = [
                    {"organization": {"projectV2": {"id": "P"}}},
                    {"node": {"fields": {"nodes": [field], "pageInfo": {"hasNextPage": False}}}},
                    {"node": {"items": {"nodes": [], "pageInfo": {"hasNextPage": False}}}},
                ]
                context = [] if sync is sync_project_status else [self.context()]
                note = sync(
                    client, "owner/repo", *context, {"node_id": "NODE", "number": 73},
                    6, "In review", {"syncProject": True}, dry_run=True,
                )
                self.assertIn("would", note.casefold())
                self.assertNotIn("synced", note.casefold())
                self.assertTrue(all(call.args[0].strip().startswith("query") for call in client.graphql.call_args_list))
                self.assertTrue(all(call.args[0] == "GET" for call in client.request_json.call_args_list))


class ProjectLookupTests(unittest.TestCase):
    def make_config(self) -> str:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        definition = directory / "project.json"
        definition.write_text(json.dumps({"name": "Project Delivery Board"}), encoding="utf-8")
        config = directory / "project_setup.json"
        config.write_text(json.dumps({"projectDefinitionFile": "project.json"}), encoding="utf-8")
        return str(config)

    def test_explicit_project_number_wins_without_remote_lookup(self):
        client = Mock(spec=GitHubClient)
        number, note = resolve_project_number(client, "owner/repo", 42, config_path=self.make_config())
        self.assertEqual(number, 42)
        self.assertEqual(note, "configured explicitly")
        self.assertEqual(client.mock_calls, [])

    def test_lookup_rejects_partial_pages_and_repeated_cursors(self):
        for page in (
            None,
            {"nodes": [], "pageInfo": {}},
            {"nodes": [None], "pageInfo": {"hasNextPage": False}},
            {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": None}},
            {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "same"}},
        ):
            with self.subTest(page=page):
                client = Mock(spec=GitHubClient)
                response = {"organization": {"projectsV2": page}}
                client.graphql.side_effect = [response, response]
                with self.assertRaisesRegex(RuntimeError, "Project"):
                    list_owner_projects(client, "owner", owner_type="organization")

    def test_lookup_checks_other_pages_for_duplicate_titles(self):
        client = Mock(spec=GitHubClient)
        client.graphql.side_effect = [
            {"user": {"projectsV2": {
                "nodes": [{"id": f"P{number}", "number": number, "title": "Project Delivery Board"}],
                "pageInfo": {"hasNextPage": number == 1, "endCursor": "next"},
            }}}
            for number in (1, 2)
        ]
        with self.assertRaisesRegex(RuntimeError, "Multiple Project v2"):
            resolve_project_number(client, "owner/repo", None, config_path=self.make_config(), owner_type="user")
        self.assertEqual(client.graphql.call_args.args[1], {"login": "owner", "cursor": "next"})

    def test_unique_project_title_is_auto_discovered(self):
        client = Mock(spec=GitHubClient)
        with patch(
            "project_setup.project_lookup.list_owner_projects",
            return_value=[{"number": 6, "title": "Project Delivery Board"}],
        ):
            number, note = resolve_project_number(
                client,
                "owner/repo",
                None,
                config_path=self.make_config(),
                owner="owner",
            )
        self.assertEqual(number, 6)
        self.assertIn("auto-discovered", note)

    def test_missing_project_is_reported_without_guessing(self):
        client = Mock(spec=GitHubClient)
        with patch("project_setup.project_lookup.list_owner_projects", return_value=[]):
            number, note = resolve_project_number(
                client,
                "owner/repo",
                None,
                config_path=self.make_config(),
                owner="owner",
            )
        self.assertIsNone(number)
        self.assertIn("no Project v2 named", note)


if __name__ == "__main__":
    unittest.main()
