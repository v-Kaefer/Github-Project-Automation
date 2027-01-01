from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from project_setup.manifest import load_manifest, migrate, read_object, resolve_ownership
from project_setup.rulesets import apply_rulesets, plan_rulesets

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"


class BaseReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "rulesets.json"
        self.client = Mock()
        self.client.paginated.return_value = []
        self.definition = {
            "name": "test", "refName": {"include": ["refs/heads/main", "refs/heads/dev"]},
            "rules": [{"type": "non_fast_forward"}, {"type": "deletion"}],
            "bypassActors": [{"type": "repository_role", "id": n} for n in (2, 3)],
        }

    def plan(self):
        self.path.write_text(json.dumps({"rulesets": [self.definition]}), encoding="utf-8")
        return plan_rulesets(self.client, "example/test", str(self.path))

    def test_second_pass_ignores_order_and_empty_exclusions_but_detects_drift(self):
        _, actions = self.plan()
        remote = deepcopy(actions[0][1])
        remote.update(id=1, source_type="Repository", source="example/test")
        self.client.paginated.return_value = [remote]
        self.client.request_json.return_value = remote
        confirmation, _ = self.plan()
        remote["rules"].reverse()
        remote["bypass_actors"].reverse()
        remote["conditions"]["ref_name"]["include"].reverse()
        remote["conditions"]["ref_name"]["exclude"] = []
        apply_rulesets(self.client, "example/test", str(self.path), confirmation)
        self.assertTrue(all(call.args[0] == "GET" for call in self.client.request_json.call_args_list))
        remote["conditions"]["ref_name"]["exclude"].append("refs/heads/main")
        with self.assertRaisesRegex(ValueError, "require --confirm"):
            apply_rulesets(self.client, "example/test", str(self.path), confirmation)

    def test_invalid_actor_identifiers_never_reach_client(self):
        for actor in ({"type": "user", "login": "a?b"}, {"type": "team", "slug": "../members"},
                      {"type": "repository_role", "id": True}):
            self.definition["bypassActors"] = [actor]
            with self.subTest(actor=actor), self.assertRaises(ValueError):
                self.plan()
        self.assertFalse(self.client.mock_calls)

    def test_duplicate_keys_rejected_before_ruleset_plan(self):
        self.path.write_text('{"rulesets": [], "rulesets": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            plan_rulesets(self.client, "example/test", str(self.path))
        self.assertFalse(self.client.mock_calls)

    def test_repository_authority_only_accepts_ascii_case_variants(self):
        aggregate = read_object(ROOT / "config/project/aggregate.example.json")
        source = aggregate["sources"][0]
        source["repositories"] = ["example/kit"]
        config = migrate(load_manifest(ROOT / "project_setup.json"), aggregate)
        args = source["project"]["nodeId"], source["fields"][0]["from"]["id"]
        self.assertIsNotNone(resolve_ownership(config, "example/KIT", *args))
        self.assertIsNone(resolve_ownership(config, "example/\u212ait", *args))

    def test_qa_trust_checks_precede_candidate_checkout(self):
        manual = (WORKFLOWS / "qa-issue-generation.yml").read_text(encoding="utf-8")
        live = (WORKFLOWS / "qa-live.yml").read_text(encoding="utf-8")
        self.assertLess(manual.index('refs/heads/$DEFAULT_BRANCH'), manual.index("actions/checkout"))
        self.assertIn('"${QA_REPOSITORY,,}" == "${GITHUB_REPOSITORY,,}"', manual)
        self.assertIn("APPROVED_SHA: ${{ vars.QA_APPROVED_SHA }}", live)
        self.assertLess(live.index('"$APPROVED_SHA" != "$HEAD_SHA"'), live.index("actions/checkout"))

    def test_setup_dry_run_withholds_pat_and_app_key(self):
        setup = (WORKFLOWS / "project-setup.yml").read_text(encoding="utf-8")
        self.assertIn("if: ${{ !inputs.dry_run && vars.PROJECT_SETUP_APP_ID", setup)
        for line in setup.splitlines():
            if "secrets.PROJECT_SETUP_PAT" in line:
                self.assertIn("!inputs.dry_run &&", line)
