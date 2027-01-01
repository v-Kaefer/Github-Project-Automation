from pathlib import Path
import re
from unittest import TestCase
from unittest.mock import Mock
from project_setup.aggregate import reconcile
from project_setup.aggregate_api import Board
from project_setup.manifest import load_manifest, migrate, read_object
from project_setup.github import GitHubClient


class AdapterTests(TestCase):
    def setUp(self):
        self.client = GitHubClient("")
        self.board = Board(self.client)

    def test_readback_after_ambiguous_mutation(self):
        for outcome in [TimeoutError(), {"errors": [{"message": "ambiguous"}]}, {"data": {}}]:
            self.client.request_json = Mock(side_effect=[outcome])
            self.board.items = Mock(return_value={"N": {"id": "I", "values": {"F": 0}}})
            self.board.assign("P", "I", "N", {"field": "F", "after": 0, "kind": "number"})
            self.client.request_json.assert_called_once()
            self.board.items.assert_called_once_with("P", "N")

    def test_duplicate_add_readback_never_retries(self):
        self.client.graphql = Mock(side_effect=RuntimeError("already exists"))
        self.board.items = Mock(return_value={"N": {"id": "I", "archived": False}})
        self.assertEqual(self.board.add("P", "N"), "I")
        self.client.graphql.assert_called_once()

    def test_typed_mutations(self):
        for kind, key, value in [("single_select", "singleSelectOptionId", "o"), ("text", "text", "label"),
                                 ("date", "date", "2027-01-01"), ("number", "number", 0),
                                 ("iteration", "iterationId", "it"), ("text", None, None)]:
            action = ("clear" if key is None else "update") + "ProjectV2ItemFieldValue"
            self.client.graphql = Mock(return_value={action: {"projectV2Item": {"id": "I"}}})
            self.board.assign("P", "I", "N", {"field": "F", "after": value, "kind": kind})
            data = self.client.graphql.call_args.args[1]["input"]
            self.assertEqual(data.get("value"), {key: value} if key else None)

    def test_targeted_rows_and_incomplete_nested_page(self):
        values = {"totalCount": 1, "nodes": [{"__typename": "ProjectV2ItemFieldNumberValue",
                  "field": {"id": "F"}, "number": 0}], "pageInfo": {"hasNextPage": False}}
        row = {"id": "I", "content": {"id": "N", "repository": {"nameWithOwner": "org/a"}},
               "project": {"id": "P"}, "isArchived": False, "fieldValues": values}
        page = {"totalCount": 1, "nodes": [row], "pageInfo": {"hasNextPage": False}}
        self.client.graphql = Mock(return_value={"node": {"projectItems": page}})
        self.assertEqual(self.board.items("P", "N")["N"]["values"], {"F": 0})
        self.assertIn("projectItems(", self.client.graphql.call_args.args[0])
        values["nodes"] = []
        with self.assertRaises(RuntimeError):
            self.board.items("P", "N")
        del page["totalCount"]
        with self.assertRaisesRegex(RuntimeError, "count"):
            self.board.items("P", "N")

    def test_inaccessible_source_blocks_scan(self):
        self.client.request_json = Mock(return_value={})
        with self.assertRaisesRegex(RuntimeError, "source repository"):
            self.board.verify({"sources": [{"repositories": ["example/web"]}]})

    def test_archived_destination_is_visible_in_full_and_targeted_plans(self):
        root = Path(__file__).resolve().parents[1]
        config = migrate(load_manifest(root / "project_setup.json"),
                         read_object(root / "config/project/aggregate.example.json"))
        source, target, content = "PVT_web", "PVT_summary", "N"

        def item(project, archived):
            return {"id": "I_" + project, "content": {"__typename": "Issue", "id": content,
                    "repository": {"nameWithOwner": "example/web"}}, "project": {"id": project},
                    "isArchived": archived, "fieldValues": {"totalCount": 0, "nodes": [],
                    "pageInfo": {"hasNextPage": False}}}

        rows = {source: [item(source, False)], target: [item(target, True)], "PVT_api": []}

        def graphql(query, variables):
            if query.startswith("query BoardItems"):
                items = rows[variables["id"]]
                # GitHub's live schema defaults to NOT_ARCHIVED. Emulate it so
                # this regression fails unless the query explicitly asks for both.
                match = re.search(r"archivedStates:\s*\[([^]]*)\]", query)
                states = {value.strip() for value in match[1].split(",")} if match else {"NOT_ARCHIVED"}
                items = [row for row in items if ("ARCHIVED" if row["isArchived"] else "NOT_ARCHIVED") in states]
                key = "items"
            else:
                self.assertEqual(variables["id"], content)
                self.assertIn("includeArchived:true", query)
                items = rows[source] + rows[target]
                key = "projectItems"
            return {"node": {key: {"totalCount": len(items), "nodes": items,
                                   "pageInfo": {"hasNextPage": False}}}}

        self.client.graphql = Mock(side_effect=graphql)
        self.board.verify = Mock()
        self.board.add = Mock()
        self.board.assign = Mock()
        for scope in (None, content):
            preview = reconcile(config, self.board, content=scope)
            self.assertTrue(preview["dry_run"])
            self.assertEqual(preview["writes"], 0)
            self.assertEqual(preview["changes"], [])
            self.assertEqual(preview["conflicts"], [[content, "archived or conflicting destination"]])
            with self.assertRaisesRegex(ValueError, "Stale or conflicting projection"):
                reconcile(config, self.board, content=scope, confirm=preview["plan_id"])
        self.board.add.assert_not_called()
        self.board.assign.assert_not_called()
