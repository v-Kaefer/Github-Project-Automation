from __future__ import annotations

from unittest import TestCase
from unittest.mock import Mock, patch

from project_setup.github import GitHubClient
from project_setup.pr_sync import status_option_id
from project_setup.project import ensure_fields, single_select_option_inputs, update_single_select_field


class ProjectFieldReconciliationTests(TestCase):
    def setUp(self):
        self.client = Mock(spec=GitHubClient)
        self.options = [
            {"id": "TODO", "name": "Todo", "color": "YELLOW", "description": "Triage"},
            {"id": "ACTIVE", "name": "In Progress", "color": "BLUE", "description": "Started"},
            {"id": "DONE", "name": "Done", "color": "GREEN", "description": ""},
        ]
        self.field = {
            "__typename": "ProjectV2SingleSelectField",
            "id": "STATUS",
            "name": "Status",
            "dataType": "SINGLE_SELECT",
            "options": self.options,
        }
        self.desired = {"name": "Status", "type": "single_select", "options": ["In progress", "In review", "Done"]}
        self.definition = {"fields": [self.desired]}
        self.new_option = {"name": "In review", "color": "GRAY", "description": ""}
        self.reconciled = {**self.field, "options": [*self.options, {**self.new_option, "id": "REVIEW"}]}

    def page(self, field):
        return {"node": {"fields": {"nodes": [field], "pageInfo": {"hasNextPage": False}}}}

    def test_option_inputs_keep_unlisted_ids_order_case_and_metadata(self):
        self.assertEqual(
            single_select_option_inputs(self.field, self.desired),
            [*self.options, self.new_option],
        )
        self.assertEqual(len(self.options), 3)

    def test_preserved_variants_cannot_steal_status_assignments(self):
        self.assertEqual(status_option_id(self.field, "in-progress"), "ACTIVE")
        variants = {"options": [*self.options, {"id": "OTHER", "name": "in-progress"}]}
        self.assertEqual(status_option_id(variants, "IN-PROGRESS"), "OTHER")
        self.assertEqual(status_option_id(variants, "In progress"), "ACTIVE")
        self.assertIsNone(status_option_id(variants, "in_progress"))

    def test_missing_list_or_invalid_configuration_never_writes(self):
        cases = [
            ({"options": None}, self.desired, RuntimeError),
            (self.field, {"options": "Done"}, ValueError),
            (self.field, {"options": [""]}, ValueError),
        ]
        for existing, desired, error in cases:
            with self.subTest(desired=desired), self.assertRaises(error):
                update_single_select_field(self.client, existing, desired)
        self.client.graphql.assert_not_called()

    def test_ensure_fields_reads_metadata_appends_once_and_converges(self):
        self.client.graphql.side_effect = [
            self.page(self.field),
            {"node": self.field},
            {"updateProjectV2Field": {"projectV2Field": {"id": "STATUS"}}},
            self.page(self.reconciled),
            self.page(self.reconciled),
        ]
        for _ in range(2):
            fields = ensure_fields(self.client, "PROJECT", self.definition)
            self.assertEqual(fields["Status"], self.reconciled)
        calls = self.client.graphql.call_args_list
        self.assertIn("options { id name color description }", calls[0].args[0])
        self.assertEqual(calls[1].args[1], {"field": "STATUS"})
        mutations = [call for call in calls if "mutation" in call.args[0]]
        self.assertEqual(len(mutations), 1)
        self.assertIn("updateProjectV2Field", mutations[0].args[0])
        self.assertEqual(mutations[0].args[1], {"field": "STATUS", "options": [*self.options, self.new_option]})

    @patch("project_setup.project.update_single_select_field")
    @patch("project_setup.project.list_project_fields")
    def test_reconciliation_uses_the_supplied_client(self, list_fields, update_field):
        list_fields.side_effect = [[self.field], [self.reconciled]]
        result = ensure_fields(self.client, "PROJECT", self.definition)
        update_field.assert_called_once_with(self.client, self.field, self.desired)
        self.assertEqual(result["Status"], self.reconciled)

    def test_extra_options_and_different_order_do_not_trigger_a_write(self):
        for names in (["Done", "In progress"], [], ["TODO"]):
            with self.subTest(names=names):
                self.client.reset_mock()
                self.client.graphql.return_value = self.page(self.field)
                ensure_fields(self.client, "PROJECT", {"fields": [{**self.desired, "options": names}]})
                self.client.graphql.assert_called_once()
                self.assertNotIn("mutation", self.client.graphql.call_args.args[0])

    def test_dry_run_only_reads(self):
        self.client.graphql.return_value = self.page(self.field)
        self.assertEqual(ensure_fields(self.client, "PROJECT", self.definition, dry_run=True)["Status"], self.field)
        self.client.graphql.assert_called_once()
        self.assertNotIn("mutation", self.client.graphql.call_args.args[0])

    def test_missing_option_metadata_blocks_replacement(self):
        for key in ("id", "name", "color", "description"):
            with self.subTest(key=key):
                partial = self.options[0].copy()
                del partial[key]
                self.client.reset_mock()
                self.client.graphql.return_value = self.page({**self.field, "options": [partial]})
                with self.assertRaisesRegex(RuntimeError, "incomplete"):
                    ensure_fields(self.client, "PROJECT", self.definition)
                self.client.graphql.assert_called_once()

    def test_concurrent_edit_stops_the_write(self):
        edited = {**self.field, "options": [{**self.options[0], "description": "Manual edit"}, *self.options[1:]]}
        self.client.graphql.return_value = {"node": edited}
        with self.assertRaisesRegex(RuntimeError, "changed"):
            update_single_select_field(self.client, self.field, self.desired)
        self.client.graphql.assert_called_once()
        self.assertNotIn("mutation", self.client.graphql.call_args.args[0])

    def test_ambiguous_result_is_not_reported_as_success_or_retried(self):
        self.client.graphql.side_effect = [{"node": self.field}, {"updateProjectV2Field": None}]
        with self.assertRaisesRegex(RuntimeError, "confirm"):
            update_single_select_field(self.client, self.field, self.desired)
        self.assertEqual(self.client.graphql.call_count, 2)
