from copy import deepcopy
import hashlib
import hmac
import json
from unittest import TestCase
from tempfile import TemporaryDirectory
from pathlib import Path

from project_setup.aggregate import fingerprint
from project_setup.queue_worker import AutoPolicy, run_once, signed_event
from test_queueing import Store


class WorkerTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "jobs.db"
        self.store = Store()
        self.config = {
            "schemaVersion": 1, "profile": "aggregate", "labelsFile": "a", "milestonesFile": "b",
            "projectDefinitionFile": "c", "backlogManifestFile": "d",
            "aggregate": {
                "destination": {"nodeId": "TARGET", "number": 1, "owner": "team"},
                "sources": [{"project": {"nodeId": "SOURCE", "number": 2, "owner": "team"},
                             "repositories": ["team/web", "team/api"],
                             "fields": [{"from": {"id": "field", "type": "text"},
                                         "to": {"id": "out", "type": "text"},
                                         "ownership": "source", "clear": "preserve"}]}],
            },
        }
        self.secret = b"x" * 32
        self.event = {"repository": {"full_name": "team/web", "fork": False},
                      "issue": {"node_id": "N1", "body": "private payload",
                                "repository_url": "https://api.github.com/repos/team/web"}}

    def send(self, *, delivery="12aa", wrong_secret=False, event_type="issues", event=None):
        body = json.dumps(self.event if event is None else event).encode()
        signature = hmac.new(b"wrong" if wrong_secret else self.secret, body, hashlib.sha256).hexdigest()
        return signed_event(self.db, self.config, self.secret, {
            "X-Hub-Signature-256": "sha256=" + signature, "X-GitHub-Event": event_type,
            "X-GitHub-Delivery": delivery,
        }, body)

    def step(self, now, policy=None):
        return run_once(self.db, self.config, lambda: self.store, now=now, interval=86400,
                        retry_base=30, policy=policy)

    def test_webhook_signature_and_routing(self):
        self.assertEqual(self.send(wrong_secret=True)[0], 401)
        self.assertEqual(self.send(event_type="push")[1]["status"], "skipped")
        fork = deepcopy(self.event)
        fork["repository"]["fork"] = True
        self.assertEqual(self.send(event=fork)[1]["status"], "skipped")
        self.assertFalse(self.db.exists())
        self.assertEqual(self.send()[1]["status"], "queued")
        self.assertEqual(self.send()[1]["status"], "duplicate")
        self.assertNotIn(b"private payload", self.db.read_bytes())

    def test_default_report_only_then_approved_projection_and_noop(self):
        self.send()
        report = self.step(1)
        self.assertEqual(report["status"], "planned")
        self.assertEqual(self.store.metrics["writes"], 0)
        policy = AutoPolicy(fingerprint(self.config), 4)
        self.assertEqual(self.step(2, policy)["status"], "applied")  # pending full scan
        self.assertEqual(self.store.metrics["writes"], 4)
        self.assertEqual(self.step(31, policy)["writes"], 0)  # pending targeted job
        self.send(delivery="13aa")
        self.assertEqual(self.step(32, policy)["writes"], 0)
        self.assertEqual(self.step(86401, policy)["writes"], 0)  # daily full scan

    def test_config_bound_and_clear_guards(self):
        self.send()
        with self.assertRaises(ValueError):
            self.step(1, AutoPolicy("bad", 10))
        self.assertEqual(self.store.metrics["writes"], 0)
        self.assertEqual(self.step(1, AutoPolicy(fingerprint(self.config), 1))["status"], "blocked")
        self.assertEqual(self.store.metrics["writes"], 0)
        self.config["aggregate"]["sources"][0]["fields"][0]["clear"] = "when_source_empty"
        self.store.tables["SOURCE"]["N1"]["values"].clear()
        self.store.tables["TARGET"]["N1"] = {"id": "N1dst", "repo": "team/web", "archived": False,
                                            "values": {"out": "preserve value"}}
        report = self.step(31, AutoPolicy(fingerprint(self.config), 10))
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(self.store.tables["TARGET"]["N1"]["values"]["out"], "preserve value")

    def test_backoff_persists_after_restart(self):
        self.send()
        policy = AutoPolicy(fingerprint(self.config), 4)
        self.store.fail = True
        self.assertEqual(self.step(1, policy)["status"], "failed")
        self.assertEqual(self.step(2, policy)["status"], "failed")  # independent full job
        self.assertEqual(self.step(3, policy)["status"], "idle")
        self.store.fail = False
        self.assertEqual(self.step(61, policy)["status"], "applied")

    def test_unattended_write_requires_app_not_pat(self):
        from unittest.mock import MagicMock, patch
        from project_setup.queue_worker import service_board
        policy = AutoPolicy(fingerprint(self.config), 4)
        client = MagicMock(source="PROJECT_SETUP_PAT", metrics={})
        with patch("project_setup.queue_worker.require_project_client", return_value=client):
            self.assertIs(service_board("team/web", self.config, None).client, client)
            with self.assertRaisesRegex(ValueError, "require a scoped GitHub App"):
                service_board("team/web", self.config, policy)
            client.source = "github-app"
            self.assertIs(service_board("team/web", self.config, policy).client, client)

    def test_partial_automatic_write_failure_is_not_report_only(self):
        self.send()
        policy = AutoPolicy(fingerprint(self.config), 4)
        self.store.fail = True
        report = self.step(1, policy)
        self.assertEqual(report["status"], "failed")
        self.assertFalse(report["dry_run"])
        self.assertEqual(report["api"]["writes"], 1)
        self.assertIn("N1", self.store.tables["TARGET"])

    def test_report_only_and_policy_blocks_remain_dry_run(self):
        self.send()
        self.assertTrue(self.step(1)["dry_run"])
        report = self.step(2, AutoPolicy(fingerprint(self.config), 1))
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(report["dry_run"])
        self.assertEqual(self.store.metrics["writes"], 0)

    def test_authentication_failure_before_apply_is_report_only(self):
        self.send()
        policy = AutoPolicy(fingerprint(self.config), 4)

        def unavailable():
            raise RuntimeError("Authentication failed")

        report = run_once(self.db, self.config, unavailable, now=1, policy=policy)
        self.assertEqual(report["status"], "failed")
        self.assertTrue(report["dry_run"])

    def test_blocked_job_cannot_starve_healthy_eligible_job_with_long_poll(self):
        self.send()
        self.store.tables["TARGET"]["N2"] = {
            "id": "N2dst", "repo": "team/web", "archived": False, "values": {"out": "old"}}
        next_event = deepcopy(self.event)
        next_event["issue"]["node_id"] = "N2"
        self.send(delivery="13aa", event=next_event)
        policy = AutoPolicy(fingerprint(self.config), 1)
        self.assertEqual(self.step(1, policy)["status"], "blocked")
        # Both jobs are eligible now, even the previously blocked oldest job.
        report = self.step(60, policy)
        self.assertEqual(report["status"], "applied")
        self.assertEqual(report["writes"], 1)
        self.assertEqual(self.store.tables["TARGET"]["N2"]["values"]["out"], "raw credential")
        self.assertNotIn("N1", self.store.tables["TARGET"])
