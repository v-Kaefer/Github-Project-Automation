"""Offline safety contract for the explicitly authorized live aggregate gate."""
import unittest
from unittest.mock import MagicMock, patch

from live_aggregate import scope, validate_fixtures, run, wait_readback


class LiveAggregateContract(unittest.TestCase):
    def test_scope_rejects_source_same_repo_cross_owner_and_invalid_number(self):
        for values in (
            ("example/gpa", "example/gpa", "example/b", 1, 2),
            ("example/gpa", "example/a", "Example/A", 1, 2),
            ("example/gpa", "example/a", "other/b", 1, 2),
            ("example/gpa", "example/a", "example/b", 0, 2),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                scope(*values)
        self.assertEqual(scope("Example/GPA", "Example/A", "example/b", 1, 2),
                         [("example/a", 1), ("example/b", 2)])

    def test_unmarked_fixture_prohibits_project_creation(self):
        client = MagicMock()
        client.request_json.return_value = {"full_name": "example/a", "archived": False, "fork": False}
        client.get_issue.return_value = {"number": 1, "repository_url": "https://api.github.com/repos/example/a",
                                         "state": "open", "node_id": "A", "labels": []}
        with self.assertRaises(ValueError):
            run(client, "example/gpa", "example/a", "example/b", 1, 2, "test")
        client.graphql.assert_not_called()

    @patch("live_aggregate.list_owner_projects", return_value=[])
    @patch("live_aggregate.resolve_owner_type", return_value="organization")
    @patch("live_aggregate.delete_project")
    @patch("live_aggregate.exercise")
    @patch("live_aggregate.validate_fixtures", return_value=[("example/a", "A"), ("example/b", "B")])
    def test_failure_cleans_only_returned_ids(self, verify, exercise, delete, owner_type, listing):
        client = MagicMock()

        def failed(client, verified, run_id, created):
            created.extend(["owned-one", "owned-two"])
            raise RuntimeError("simulated")

        exercise.side_effect = failed
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            run(client, "example/gpa", "example/a", "example/b", 1, 2, "test")
        self.assertEqual([call.args[1] for call in delete.call_args_list], ["owned-two", "owned-one"])

    def test_valid_fixtures(self):
        client = MagicMock()
        fixtures = [("example/a", 1), ("example/b", 2)]
        client.request_json.side_effect = [{"full_name": repo, "archived": False, "fork": False}
                                           for repo, _ in fixtures]
        client.get_issue.side_effect = [{"number": number, "state": "open", "node_id": str(number),
                                         "repository_url": "https://api.github.com/repos/" + repo,
                                         "labels": [{"name": "gpa:qa-fixture"}]} for repo, number in fixtures]
        self.assertEqual(validate_fixtures(client, fixtures), [("example/a", "1"), ("example/b", "2")])

    @patch("live_aggregate.time.sleep")
    def test_readback_waits_for_exact_state_and_never_writes(self, sleep):
        read = MagicMock(side_effect=[{}, {"field": "old"}, {"field": "expected"}])
        self.assertEqual(wait_readback(read, lambda row: row.get("field") == "expected", "not converged"), {"field": "expected"})
        self.assertEqual(read.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch("live_aggregate.time.sleep")
    def test_readback_fails_when_state_never_converges(self, sleep):
        read = MagicMock(return_value={"field": "wrong"})
        with self.assertRaisesRegex(RuntimeError, "not converged"):
            wait_readback(read, lambda row: row.get("field") == "expected", "not converged")
        self.assertEqual(read.call_count, 7)
