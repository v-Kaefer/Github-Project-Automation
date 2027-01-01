import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from project_setup.queueing import enqueue, process, register_queue, route_event, tick


class Store:
    def __init__(self):
        self.tables = {"SOURCE": {}, "TARGET": {}}
        for node in ("N1", "N2"):
            self.tables["SOURCE"][node] = {
                "id": node + "src", "repo": "team/web", "archived": False, "values": {"field": "raw credential"},
            }
        self.metrics = {"reads": 0, "writes": 0, "retries": 0, "secret": "raw credential"}
        self.fail = False

    def verify(self, spec):
        self.metrics["reads"] += 1

    def items(self, board, content):
        self.metrics["reads"] += 1
        return deepcopy({k: v for k, v in self.tables[board].items() if content is None or k == content})

    def add(self, board, node):
        self.metrics["writes"] += 1
        assert node not in self.tables[board]
        self.tables[board][node] = {"id": node + "dst", "repo": "team/web", "archived": False, "values": {}}
        return node + "dst"

    def assign(self, board, item_id, node, op):
        if self.fail:
            raise RuntimeError("raw credential")
        self.metrics["writes"] += 1
        self.tables[board][node]["values"][op["field"]] = op["after"]


class QueueTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "queue.db"
        self.config = {
            "schemaVersion": 1, "profile": "aggregate", "labelsFile": "a", "milestonesFile": "b",
            "projectDefinitionFile": "c", "backlogManifestFile": "d",
            "aggregate": {
                "destination": {"nodeId": "TARGET", "number": 1, "owner": "team"},
                "sources": [{"project": {"nodeId": "SOURCE", "number": 2, "owner": "team"},
                             "repositories": ["Team/Web", "team/api"],
                             "fields": [{"from": {"id": "field", "type": "text"},
                                         "to": {"id": "out", "type": "text"},
                                         "ownership": "source", "clear": "preserve"}]}],
            },
        }
        self.store = Store()

    def submit(self, node="N1", delivery="id", repo="team/web", **kwargs):
        return enqueue(self.db, self.config, repo, node, delivery, trusted=True, **kwargs)["status"]

    def run_job(self, confirm=None):
        return process(self.db, self.config, self.store, live=confirm is not None, confirm=confirm)

    def test_trust_fork_and_unauthorized_rejected_before_db(self):
        self.assertEqual(enqueue(self.db, self.config, "team/web", "N1", "id")["status"], "skipped")
        self.assertEqual(self.submit(fork=True), "skipped")
        self.assertEqual(self.submit(repo="external/web"), "skipped")
        self.assertFalse(self.db.exists())
        with self.assertRaises(ValueError):
            self.submit(node="")
        with self.assertRaises(ValueError):
            process(self.db, self.config, self.store, live=True)
        with self.assertRaises(ValueError):
            process(self.db, self.config, self.store, confirm="id")
        self.assertEqual(self.store.metrics["reads"], 0)

    def test_dedup_out_of_order_coalescing_redaction_and_zero_repeat_writes(self):
        self.assertEqual(self.submit(delivery="raw delivery 2"), "queued")
        self.assertEqual(self.submit(delivery="raw delivery 2", repo="Team/WEB"), "duplicate")
        self.assertEqual(self.submit(delivery="raw delivery 1"), "coalesced")
        plan = self.run_job()
        self.assertEqual((plan["pending"], plan["notifications"], plan["writes"]), (1, 2, 0))
        self.assertNotIn("raw", json.dumps(plan))
        self.assertNotIn("secret", json.dumps(plan))
        self.assertNotIn(b"raw delivery", self.db.read_bytes())
        self.assertEqual(self.store.tables["TARGET"], {})
        self.store.tables["SOURCE"]["N1"]["values"]["field"] = "latest"
        self.assertEqual(self.run_job(plan["plan_id"])["status"], "failed")
        self.assertEqual(self.store.metrics["writes"], 0)
        result = self.run_job(self.run_job()["plan_id"])
        self.assertEqual(result["api"]["writes"], 2)
        self.assertEqual(result["writes"], 2)
        self.assertEqual(self.store.tables["TARGET"]["N1"]["values"]["out"], "latest")
        self.assertNotIn("N2", self.store.tables["TARGET"])
        self.assertEqual(self.submit(delivery="raw delivery 2"), "duplicate")
        self.submit(delivery="older")
        self.assertEqual(self.run_job(self.run_job()["plan_id"])["writes"], 0)
        self.assertEqual(self.run_job()["status"], "idle")

    def test_trusted_envelope_is_only_a_refresh_hint(self):
        repo = {"full_name": "team/web", "fork": False}
        pr = {"node_id": "N1", "body": "untrusted", "base": {"repo": repo}, "head": {"repo": repo}}
        event = {"repository": repo, "pull_request": pr}
        self.assertEqual(route_event(self.db, self.config, event, "a")["status"], "skipped")
        pr["head"] = {"repo": {"full_name": "fork/web"}}
        self.assertEqual(route_event(self.db, self.config, event, "a", trusted=True)["status"], "skipped")
        self.assertFalse(self.db.exists())
        pr["head"] = {"repo": repo}
        self.assertEqual(route_event(self.db, self.config, event, "a", trusted=True)["status"], "queued")
        issue = {"repository": repo, "issue": {"node_id": "N2", "repository_url": "https://api.github.com/repos/team/web"}}
        self.assertEqual(route_event(self.db, self.config, issue, "b", trusted=True)["status"], "queued")
        self.assertEqual(self.run_job()["pending"], 2)
        self.assertNotIn(b"untrusted", self.db.read_bytes())

    def test_periodic_full_scan(self):
        for now, expected in ((10, "queued"), (14, "skipped"), (15, "coalesced")):
            self.assertEqual(tick(self.db, self.config, now=now, interval=5)["status"], expected)
        plan = self.run_job()
        self.assertEqual((plan["kind"], plan["changes"]), ("full", 2))
        self.assertEqual(self.run_job(plan["plan_id"])["writes"], 4)
        self.assertEqual(tick(self.db, self.config, now=20, interval=5)["status"], "queued")
        self.assertEqual(self.run_job()["changes"], 0)
        with self.assertRaises(ValueError):
            tick(self.db, self.config, interval=0)

    def test_source_mismatch_and_conflicts_rotate_behind_healthy_jobs(self):
        self.submit(repo="team/api")
        self.submit(node="missing")
        self.submit(node="N2")
        self.assertEqual(self.run_job()["status"], "failed")
        self.assertEqual(self.run_job()["status"], "conflict")
        self.assertEqual(self.run_job(self.run_job()["plan_id"])["pending"], 2)
        self.assertEqual(set(self.store.tables["TARGET"]), {"N2"})

    def test_partial_failure_requires_fresh_plan(self):
        self.submit()
        plan = self.run_job()
        self.store.fail = True
        failure = self.run_job(plan["plan_id"])
        self.assertEqual((failure["status"], failure["pending"], failure["attempts"]), ("failed", 1, 1))
        self.assertNotIn("raw", json.dumps(failure))
        self.store.fail = False
        resume = self.run_job()
        self.assertNotEqual(plan["plan_id"], resume["plan_id"])
        self.assertEqual(self.run_job(resume["plan_id"])["writes"], 1)
        self.assertEqual(self.store.metrics["writes"], 2)

    def test_concurrent_enqueues_and_workers(self):
        gate = Barrier(2)

        def send(_):
            gate.wait(timeout=5)
            return self.submit()

        def apply(plan_id):
            gate.wait(timeout=5)
            return self.run_job(plan_id)["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(send, range(2)), ["queued", "duplicate"])
            plan = self.run_job()
            self.assertCountEqual(pool.map(apply, [plan["plan_id"]] * 2), ["applied", "idle"])
        self.assertEqual(self.store.metrics["writes"], 2)

    def test_cli_requires_confirmation_before_auth_and_never_echoes_payloads(self):
        parser = argparse.ArgumentParser()
        register_queue(parser.add_subparsers())
        argv = ["queue", "process", "--db", str(self.db), "--repo", "team/web"]
        with patch("project_setup.queueing.load_manifest", return_value=self.config), patch(
            "project_setup.queueing.require_project_client"
        ) as client, patch("project_setup.queueing.Board", return_value=self.store):
            args = parser.parse_args(argv + ["--live"])
            with self.assertRaises(SystemExit):
                args.func(args)
            client.assert_not_called()
            self.submit()
            out = io.StringIO()
            with redirect_stdout(out):
                args = parser.parse_args(argv)
                self.assertEqual(args.func(args), 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "planned")
            self.assertNotIn("raw", out.getvalue())
