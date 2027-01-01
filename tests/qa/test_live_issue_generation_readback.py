from unittest import TestCase
from unittest.mock import Mock, patch

from live_issue_generation import close_if_present, issue_by_title


class IssueGenerationReadbackTests(TestCase):
    @patch("live_issue_generation.time.sleep")
    def test_polls_read_only_until_new_issue_visible(self, sleep):
        client = Mock()
        issue = {"number": 4, "title": "fixture", "state": "open"}
        client.paginated.side_effect = [[], [], [issue]]
        self.assertEqual(issue_by_title(client, "owner/sandbox", "fixture"), issue)
        self.assertEqual(client.paginated.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        client.create_issue.assert_not_called()

    def test_ambiguous_titles_are_never_closed(self):
        client = Mock()
        client.paginated.return_value = [{"number": 1, "title": "fixture"}, {"number": 2, "title": "fixture"}]
        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            close_if_present(client, "owner/sandbox", "fixture")
        client.update_issue.assert_not_called()

    @patch("live_issue_generation.time.sleep")
    def test_closes_once_and_waits_for_readback(self, sleep):
        client = Mock()
        issue = {"number": 4, "title": "fixture", "state": "open"}
        closed = dict(issue, state="closed")
        client.paginated.return_value = [issue]
        client.get_issue.side_effect = [issue, closed]
        self.assertEqual(close_if_present(client, "owner/sandbox", "fixture"), closed)
        client.update_issue.assert_called_once_with("owner/sandbox", 4, {"state": "closed", "state_reason": "not_planned"})
        sleep.assert_called_once_with(1)
