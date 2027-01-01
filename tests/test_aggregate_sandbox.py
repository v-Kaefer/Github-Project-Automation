"""Offline acceptance suite for the aggregate engine. No GitHub credentials or network."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

from project_setup.aggregate import plan, reconcile
from project_setup.manifest import load_manifest, migrate, read_object

ROOT = Path(__file__).resolve().parents[1]
WEB, API, TARGET = "PVT_web", "PVT_api", "PVT_summary"
DATE = "2027-01-15"


def configuration():
    return migrate(load_manifest(ROOT / "project_setup.json"),
                   read_object(ROOT / "config/project/aggregate.example.json"))


class Sandbox:
    """Return snapshots and count logical board calls, not HTTP requests or GraphQL points."""

    def __init__(self, count=1):
        self.tables = {WEB: {}, API: {}, TARGET: {}}
        for origin, slug in ((WEB, "web"), (API, "api")):
            for number in range(1, count + 1):
                node = f"{slug}-{number}"
                state = "planned" if number % 2 else "finished"
                self.tables[origin][node] = {
                    "id": "source-" + node, "repo": "example/" + slug, "archived": False,
                    "number": number, "values": {"status_" + slug: slug + "_" + state, "due_" + slug: DATE},
                }
        self.metrics = Counter()
        self.after_add = None
        self.fail_on_field = None

    def verify(self, spec):
        self.metrics["verify"] += 1
        assert spec["destination"]["nodeId"] == TARGET

    def items(self, project, content):
        rows = self.tables[project]
        self.metrics["scan" if content is None else "lookup"] += 1
        if content is not None:
            rows = {content: rows[content]} if content in rows else {}
        return deepcopy(rows)

    def add(self, project, node):
        assert project == TARGET and node not in self.tables[TARGET]
        self.metrics["add"] += 1
        source = next(self.tables[p][node] for p in (WEB, API) if node in self.tables[p])
        item = {"id": "target-" + node, "repo": source["repo"], "archived": False, "values": {}}
        self.tables[TARGET][node] = item
        if self.after_add:
            self.after_add(item)
        return item["id"]

    def assign(self, project, item_id, node, op):
        assert project == TARGET and self.tables[project][node]["id"] == item_id
        field = op["field"]
        if self.fail_on_field == field:
            raise RuntimeError("synthetic write failure")
        values = self.tables[project][node]["values"]
        if op["after"] is None:
            self.metrics["clear"] += 1
            del values[field]
        else:
            self.metrics["assign"] += 1
            values[field] = op["after"]


def benchmark():
    config = configuration()
    store = Sandbox(425)
    before = deepcopy(store.tables)
    dry = reconcile(config, store)
    assert dry["dry_run"] and before == store.tables
    store.metrics.clear()
    first = reconcile(config, store, confirm=dry["plan_id"])
    assert all(before[p] == store.tables[p] for p in (WEB, API))
    assert len(store.tables[TARGET]) == 850
    for node, row in store.tables[TARGET].items():
        slug, number = node.split("-")
        expected = "summary_todo" if int(number) % 2 else "summary_done"
        assert row["repo"] == "example/" + slug
        assert row["values"] == {"status_summary": expected, "due_summary": DATE}
    projected = deepcopy(store.tables)
    empty = plan(config, store)
    store.metrics.clear()
    second = reconcile(config, store, confirm=empty["plan_id"])
    assert projected == store.tables
    return {
        stage: {"changes": len(result["changes"]), "conflicts": len(result["conflicts"]),
                "writes": result["writes"], "skipped": result["skipped"], "calls": result["api"]}
        for stage, result in (("dry", dry), ("first", first), ("second", second))
    }


class AggregateSandboxTests(unittest.TestCase):
    def setUp(self):
        self.config = configuration()
        self.store = Sandbox()
        self.web = self.store.tables[WEB]["web-1"]
        self.target = self.store.tables[TARGET]

    def review(self, content=None):
        return plan(self.config, self.store, content)

    def apply_review(self, review):
        return reconcile(self.config, self.store, content=review["content"], confirm=review["plan_id"])

    def test_850_items_same_issue_numbers_and_repeat(self):
        stats = benchmark()
        scans = {"scan": 3, "verify": 1}
        self.assertEqual(stats["dry"], {"changes": 850, "conflicts": 0, "skipped": 0,
                                        "writes": 0, "calls": scans})
        self.assertEqual(stats["first"], {"changes": 850, "conflicts": 0, "skipped": 0,
                                          "writes": 2550, "calls": {**scans, "lookup": 5100,
                                                                  "add": 850, "assign": 1700}})
        self.assertEqual(stats["second"], {"changes": 0, "conflicts": 0, "skipped": 850,
                                           "writes": 0, "calls": scans})

    def test_targeted_replay_and_missing_authority(self):
        review = self.review("web-1")
        self.assertEqual(self.apply_review(review)["writes"], 3)
        self.assertEqual(set(self.target), {"web-1"})
        with self.assertRaises(ValueError):
            self.apply_review(review)
        self.assertEqual(self.apply_review(self.review("web-1"))["writes"], 0)
        self.assertEqual(self.store.metrics["scan"], 0)
        self.assertEqual(self.store.metrics["add"], 1)
        self.assertTrue(self.review("absent")["conflicts"])
        self.web["archived"] = True
        self.assertTrue(self.review("web-1")["conflicts"])
        self.web.update(archived=False, repo="example/other")
        self.assertTrue(self.review("web-1")["conflicts"])

    def test_preserve_until_explicit_clear_then_noop(self):
        self.apply_review(self.review())
        values = self.target["web-1"]["values"]
        values["notes"] = "human"
        self.web["values"].pop("due_web")
        self.assertEqual(self.apply_review(self.review())["writes"], 0)
        self.assertEqual(values["due_summary"], DATE)
        self.config["aggregate"]["sources"][0]["fields"][1]["clear"] = "when_source_empty"
        self.assertEqual(self.apply_review(self.review())["writes"], 1)
        self.assertEqual(values, {"status_summary": "summary_todo", "notes": "human"})
        self.assertEqual(self.apply_review(self.review())["writes"], 0)
        self.assertEqual(self.store.metrics["clear"], 1)

    def test_numeric_zero_is_data_and_unmanaged_fields_survive(self):
        self.config["aggregate"]["sources"][0]["fields"].append({
            "from": {"id": "points", "type": "number"}, "to": {"id": "estimate", "type": "number"},
            "ownership": "source", "clear": "when_source_empty",
        })
        self.web["values"].update(points=0, private="do not copy")
        self.assertEqual(self.apply_review(self.review("web-1"))["writes"], 4)
        values = self.target["web-1"]["values"]
        self.assertEqual(values["estimate"], 0)
        self.assertNotIn("private", values)
        self.assertEqual(self.apply_review(self.review("web-1"))["writes"], 0)

    def test_order_independence_and_stale_config(self):
        self.store = Sandbox(12)
        review = self.review()
        for project, rows in self.store.tables.items():
            self.store.tables[project] = dict(reversed(list(rows.items())))
        self.assertEqual(self.review(), review)
        self.config["aggregate"]["sources"][0]["fields"][1]["clear"] = "when_source_empty"
        with self.assertRaises(ValueError):
            self.apply_review(review)
        self.assertFalse(self.store.tables[TARGET])

    def test_unmapped_blocks_whole_plan(self):
        self.web["values"]["status_web"] = "unknown"
        review = self.review()
        self.assertIn(["web-1", "status_web", "unmapped option"], review["conflicts"])
        with self.assertRaises(ValueError):
            self.apply_review(review)
        self.assertFalse(self.target)

    def test_partial_failure_resumes_only_missing_field(self):
        self.store.fail_on_field = "due_summary"
        review = self.review("web-1")
        with self.assertRaisesRegex(RuntimeError, "synthetic write failure"):
            self.apply_review(review)
        self.assertEqual(self.target["web-1"]["values"], {"status_summary": "summary_todo"})
        self.store.fail_on_field = None
        with self.assertRaises(ValueError):
            self.apply_review(review)
        self.assertEqual(self.apply_review(self.review("web-1"))["writes"], 1)
        self.assertEqual(self.store.metrics["add"], 1)
        self.assertEqual(self.store.metrics["assign"], 2)

    def test_manual_change_invalidates_review(self):
        self.apply_review(self.review())
        self.web["values"]["status_web"] = "web_finished"
        review = self.review()
        values = self.target["web-1"]["values"]
        values.update(status_summary="manual", notes="human")
        with self.assertRaises(ValueError):
            self.apply_review(review)
        self.assertEqual(values["status_summary"], "manual")
        self.assertEqual(self.apply_review(self.review())["writes"], 1)
        self.assertEqual(values["status_summary"], "summary_done")
        self.assertEqual(values["notes"], "human")

    def test_source_changed_between_add_and_assign(self):
        self.store.after_add = lambda item: self.web["values"].update(status_web="web_finished")
        with self.assertRaisesRegex(RuntimeError, "Source changed"):
            self.apply_review(self.review("web-1"))
        self.assertEqual(self.target["web-1"]["values"], {})

    def test_destination_changed_between_add_and_assign(self):
        self.store.after_add = lambda item: item["values"].update(status_summary="manual")
        with self.assertRaisesRegex(RuntimeError, "Destination changed"):
            self.apply_review(self.review("web-1"))
        self.assertEqual(self.target["web-1"]["values"], {"status_summary": "manual"})

    def test_destination_collision_or_archive_blocks_all(self):
        self.apply_review(self.review("web-1"))
        for repo, archived in (("example/api", False), ("example/web", True)):
            self.target["web-1"].update(repo=repo, archived=archived)
            review = self.review()
            self.assertTrue(review["conflicts"])
            with self.assertRaises(ValueError):
                self.apply_review(review)
            self.assertNotIn("api-1", self.target)

    def test_duplicate_authority_rejected_before_writes(self):
        api = self.store.tables[API]
        api["web-1"] = api.pop("api-1")
        with self.assertRaisesRegex(ValueError, "Multiple source authorities"):
            self.review()
        self.assertFalse(self.target)


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        print(json.dumps(benchmark(), sort_keys=True))
    else:
        unittest.main()
