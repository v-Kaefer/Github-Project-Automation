from __future__ import annotations

import io
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from project_setup.github import API_BASE, GitHubClient, GitHubRequestError, mutate_with_readback
from project_setup.project import add_issue_to_project, list_project_fields, list_project_items, sync_issue_fields


class Response(io.BytesIO):
    def __init__(self, data, **headers):
        super().__init__(json.dumps(data).encode())
        self.headers = headers


def page(key, nodes, cursor=None, **extra):
    info = {"hasNextPage": cursor is not None, "endCursor": cursor}
    return {"node": {key: {"nodes": nodes, "pageInfo": info, **extra}}}


class ClientPaginationTests(TestCase):
    def setUp(self):
        self.client = GitHubClient("")

    def test_851_items_and_fields_with_isolated_schema_cache(self):
        def read(query, variables):
            index = int(variables["cursor"] or 0)
            stop = min(index + 100, 851)
            cursor = str(stop) if stop < 851 else None
            if "fields(first" in query:
                nodes = [{"id": str(i), "name": f"Field {i}"} for i in range(index, stop)]
                return page("fields", nodes, cursor, totalCount=851)
            nodes = [{"id": str(i), "content": {"__typename": "Issue", "id": f"I{i}"}} for i in range(index, stop)]
            return page("items", nodes, cursor, totalCount=851)

        with patch.object(self.client, "graphql", side_effect=read) as api:
            items = list_project_items(self.client, "P")
            self.assertEqual((len(items), items["I850"]), (851, "850"))
            fields = list_project_fields(self.client, "P")
            self.assertEqual(len(fields), 851)
            fields[0]["name"] = "Changed"
            self.assertEqual(list_project_fields(self.client, "P")[0]["name"], "Field 0")
            self.assertEqual(api.call_count, 18)
            list_project_fields(self.client, "P", refresh=True)
            self.assertEqual(api.call_count, 27)
            self.assertEqual(GitHubClient("").schema_cache, {})

    def test_partial_repeated_or_changing_page_is_never_cached(self):
        a = {"id": "a", "name": "A"}
        b = {"id": "b", "name": "B"}
        for last in (page("fields", [None]), page("fields", [a]), page("fields", [b], "next", totalCount=2),
                     page("fields", [], totalCount=2), page("fields", [b], totalCount=3),
                     page("fields", [a], totalCount=2), page("fields", [None], totalCount=2)):
            with self.subTest(last=last), patch.object(
                self.client, "graphql", side_effect=[page("fields", [a], "next", totalCount=2), last]
            ), self.assertRaises(RuntimeError):
                list_project_fields(self.client, "P")
            self.assertEqual(self.client.schema_cache, {})

    def test_rest_851_and_repeated_page(self):
        rows = [{"id": i} for i in range(851)]
        with patch.object(self.client, "request_json", side_effect=[rows[i:i+100] for i in range(0, 851, 100)]):
            self.assertEqual(self.client.paginated(API_BASE + "/repos/o/r/issues"), rows)
        with patch.object(self.client, "request_json", return_value=rows[:100]), self.assertRaisesRegex(RuntimeError, "Repeated"):
            self.client.paginated(API_BASE + "/repos/o/r/issues")

    @patch("project_setup.github.urllib.request.urlopen")
    def test_rest_short_page_follows_only_trusted_links(self, api):
        url = API_BASE + "/repos/o/r/issues"
        api.side_effect = [Response([{"id": 1}], Link=f'<{url}?page=2>; rel="next"'), Response([{"id": 2}])]
        self.assertEqual(len(self.client.paginated(url)), 2)
        self.assertEqual(api.call_args.args[0].full_url, url + "?page=2")
        api.side_effect = [Response([{"id": 1}], Link='<https://example.org/>; rel="next"')]
        with self.assertRaises(ValueError):
            self.client.paginated(url)
        self.assertEqual(api.call_count, 3)

    @patch("project_setup.github.time.sleep")
    @patch("project_setup.github.urllib.request.urlopen")
    def test_read_backoff_metrics_and_partial_data(self, api, sleep):
        busy = HTTPError(API_BASE, 429, "", {"Retry-After": "3"}, io.BytesIO())
        api.side_effect = [busy, Response({"data": {"ok": True}}, **{"X-RateLimit-Remaining": "82", "X-RateLimit-Reset": "100"})]
        self.assertTrue(self.client.graphql("query { ok }")["ok"])
        sleep.assert_called_once_with(3)
        self.assertEqual(self.client.metrics, {"reads": 2, "writes": 0, "retries": 1, "rate_remaining": 82, "rate_reset": 100})
        api.side_effect = [Response({"errors": [{"message": "partial"}], "data": {"ok": True}})]
        with self.assertRaisesRegex(RuntimeError, "partial"):
            self.client.graphql("query { ok }")
        api.side_effect = [HTTPError(API_BASE, 429, "", {"Retry-After": "9999"}, io.BytesIO())]
        with self.assertRaises(GitHubRequestError):
            self.client.request_json("GET", API_BASE)
        sleep.assert_called_once()

    @patch("project_setup.github.time.sleep")
    @patch("project_setup.github.urllib.request.urlopen")
    def test_timeout_confirms_added_pr_without_replaying_write(self, api, sleep):
        result = page("items", [{"id": "item", "content": {"__typename": "PullRequest", "id": "PR"}}])
        api.side_effect = [TimeoutError(), Response({"data": result})]
        self.assertEqual(add_issue_to_project(self.client, "P", "PR"), "item")
        self.assertEqual(self.client.metrics["writes"], 1)
        self.assertEqual(self.client.metrics["reads"], 1)
        sleep.assert_not_called()

    def test_unconfirmed_or_forbidden_mutation_is_never_replayed(self):
        for status in (0, 403, 503):
            write = Mock(side_effect=GitHubRequestError("POST", API_BASE, status, "error"))
            read = Mock(return_value=None)
            with self.assertRaises(GitHubRequestError):
                mutate_with_readback(write, read)
            write.assert_called_once()
            self.assertEqual(read.call_count, int(status != 403))

    def test_legacy_status_and_text_converge_and_confirm_timeout(self):
        fields = {
            "Status": {"id": "F", "name": "Status", "dataType": "SINGLE_SELECT", "options": [{"id": "O", "name": "Done"}]},
            "Milestone": {"id": "M", "name": "Milestone", "dataType": "TEXT"},
        }
        issue = {"number": 1, "labels": ["status:Done"], "milestone": {"title": "v1"}}
        empty = {"node": {"fieldValueByName": None}}
        status = {"node": {"fieldValueByName": {"field": {"id": "F"}, "optionId": "O"}}}
        text = {"node": {"fieldValueByName": {"field": {"id": "M"}, "text": "v1"}}}
        with patch.object(self.client, "graphql", side_effect=[empty, TimeoutError(), status, empty, {}, status, text]) as api:
            for _ in range(2):
                sync_issue_fields(self.client, "P", "I", issue, fields, {})
            self.assertEqual(sum("mutation" in call.args[0] for call in api.call_args_list), 2)
            self.assertTrue(all("query" in call.args[0] for call in api.call_args_list[-2:]))
