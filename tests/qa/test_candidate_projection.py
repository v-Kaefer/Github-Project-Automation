"""Exercise the production GitHub client, paging, adapter, queue and CLI against synthetic HTTP responses."""
from collections import Counter
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from project_setup.cli import main
from project_setup.manifest import load_manifest, migrate, read_object

ROOT = Path(__file__).resolve().parents[2]


def page(rows, cursor=None):
    start = int(cursor or 0)
    stop = start + 50
    return {"pageInfo": {"hasNextPage": stop < len(rows), "endCursor": str(stop)},
            "totalCount": len(rows), "nodes": rows[start:stop]}


class Response(io.BytesIO):
    headers = {"X-RateLimit-Remaining": "321", "X-RateLimit-Reset": "1800000000"}


class CandidateProjection(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = self.root / "manifest.json"
        spec = read_object(ROOT / "config/project/aggregate.example.json")
        self.config.write_text(json.dumps(migrate(load_manifest(ROOT / "project_setup.json"), spec)), encoding="utf8")
        self.boards = {"PVT_summary": {}, "PVT_web": {}, "PVT_api": {}}
        for slug in ["web", "api"]:
            for index in range(425):
                self.add("PVT_" + slug, f"{slug}_{index}", slug + "_finished")
        self.calls = Counter()

    def add(self, board, content, option=None):
        item = {"id": board + ":" + content, "isArchived": False, "project": {"id": board},
                "content": {"__typename": "Issue", "id": content,
                            "repository": {"nameWithOwner": "example/" + content.split("_")[0]}},
                "fieldValues": page([])}
        if option:
            item["fieldValues"] = self.values("status_" + content.split("_")[0], option)
        self.boards[board][content] = item
        return item

    def values(self, field, option):
        return page([{"__typename": "ProjectV2ItemFieldSingleSelectValue", "optionId": option, "field": {"id": field}}])

    def http(self, request, timeout):
        if request.method == "GET":
            self.calls["repo"] += 1
            return Response(json.dumps({"full_name": request.full_url.split("/repos/")[1]}).encode())
        data = json.loads(request.data)
        query, args = data["query"], data["variables"]
        key = args.get("id", args.get("project"))
        if "mutation" in query:
            self.calls["mutation"] += 1
            payload = args["input"]
            self.assertEqual(payload["projectId"], "PVT_summary")
            if "addProjectV2ItemById" in query:
                content = payload["contentId"]
                self.assertNotIn(content, self.boards["PVT_summary"])
                item = self.add("PVT_summary", content)
                result = {"addProjectV2ItemById": {"item": {"id": item["id"]}}}
            else:
                content = payload["itemId"].split(":")[1]
                item = self.boards["PVT_summary"][content]
                self.assertEqual(payload["value"], {"singleSelectOptionId": "summary_done"})
                item["fieldValues"] = self.values(payload["fieldId"], "summary_done")
                result = {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"]}}}
        elif "query Identity" in query:
            result = {"node": {"id": key, "owner": {"login": "example"},
                               "number": {"PVT_web": 10, "PVT_api": 11, "PVT_summary": 30}[key]}}
        elif "fields(first:" in query:
            slug = key.split("_")[1]
            opts = ["summary_todo", "summary_done"] if slug == "summary" else [slug+"_planned", slug+"_finished"]
            fields = [{"id": "status_"+slug, "name": "Status", "dataType": "SINGLE_SELECT",
                       "options": [{"id": opt} for opt in opts]},
                      {"id": "due_"+slug, "name": "Due", "dataType": "DATE"}]
            result = {"node": {"fields": page(fields)}}
        elif "query BoardItems" in query:
            self.calls["scan"] += 1
            result = {"node": {"items": page(list(self.boards[key].values()), args["cursor"])}}
        else:
            self.assertIn("query Memberships", query)
            self.calls["targeted"] += 1
            result = {"node": {"projectItems": page([b[key] for b in self.boards.values() if key in b])}}
        return Response(json.dumps({"data": result}).encode())

    def cli(self, command, *args):
        output = io.StringIO()
        with redirect_stdout(output), patch("project_setup.github.urllib.request.urlopen", side_effect=self.http), patch.dict(
            "os.environ", {"PROJECT_SETUP_AUTH": "token", "PROJECT_SETUP_PAT": "synthetic-only"}, clear=True
        ):
            self.assertEqual(main([*command, "--repo", "example/web", "--config", str(self.config), *args]), 0)
        return json.loads(output.getvalue())

    def test_full_projection_and_targeted_queue_replay(self):
        dry = self.cli(["aggregate"], "--dry-run")
        self.assertEqual((len(dry["changes"]), dry["api"]["writes"], self.calls["mutation"]), (850, 0, 0))
        first = self.cli(["aggregate"], "--live", "--confirm", dry["plan_id"])
        self.assertEqual(first["api"]["writes"], 1700)
        self.assertEqual(len(self.boards["PVT_summary"]), 850)
        review = self.cli(["aggregate"])
        again = self.cli(["aggregate"], "--live", "--confirm", review["plan_id"])
        self.assertEqual((again["writes"], again["api"]["writes"], again["skipped"]), (0, 0, 850))
        self.assertEqual(again["api"]["rate_remaining"], 321)
        self.assertEqual(self.calls["mutation"], 1700)
        self.calls.clear()
        db = str(self.root / "state.db")
        self.cli(["queue", "enqueue"], "--db", db, "--content", "web_0", "--delivery", "one", "--trusted")
        result = self.cli(["queue", "process"], "--db", db, "--dry-run")
        self.assertEqual((result["writes"], result["kind"], self.calls["scan"]), (0, "targeted", 0))
        self.assertGreater(self.calls["targeted"], 0)
