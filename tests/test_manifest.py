from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from project_setup.cli import main
from project_setup.installer import install_repository
from project_setup.manifest import (
    DEFAULT_FLAGS, FIELD_TYPES, FILES, PR_FLAGS, PROFILES, SCHEMA_VERSION,
    load_manifest, migrate, resolve_ownership, validate_manifest,
)
from project_setup.pr_sync import load_sync_config
from project_setup.related_prs import load_related_prs_config
from project_setup.runner import load_project_setup_config

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config/project/aggregate.example.json"


class ManifestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "config.json"
        self.core = load_manifest(ROOT / "project_setup.json")
        self.legacy = {k: v for k, v in self.core.items() if k not in ("$schema", "schemaVersion", "profile", "governance")}
        self.legacy["version"] = "0.2.1"
        self.definition = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.config = migrate(self.legacy, self.definition)

    def save(self, config):
        self.path.write_text(json.dumps(config), encoding="utf-8")

    def test_editor_schema_tracks_runtime_contract(self):
        schema = json.loads((ROOT / "project_setup/manifest.schema.json").read_text(encoding="utf-8"))
        properties = schema["properties"]
        self.assertEqual(properties["schemaVersion"]["const"], SCHEMA_VERSION)
        self.assertEqual(properties["profile"]["enum"], list(PROFILES))
        self.assertEqual(set(schema["required"]), {"schemaVersion", "profile", *FILES})
        self.assertEqual(set(properties["defaults"]["properties"]), set(DEFAULT_FLAGS))
        for section, flags in PR_FLAGS.items():
            declared = properties["prAutomation"]["properties"][section]["properties"]
            self.assertEqual({k for k,v in declared.items() if v["type"] == "boolean"}, set(flags))
        self.assertEqual(schema["$defs"]["field"]["properties"]["type"]["enum"], list(FIELD_TYPES))

    def test_doctor_rejects_a_conflicting_authority(self):
        self.config["aggregate"]["sources"][1]["repositories"] = ["example/web"]
        self.save(self.config)
        output = io.StringIO()
        with patch("project_setup.github.shutil.which", return_value=None), redirect_stdout(output):
            self.assertEqual(main(["doctor", "--config", str(self.path)]), 1)
        self.assertIn("duplicate repository authority", output.getvalue())

    def test_legacy_preserves_custom_values_and_is_not_rewritten(self):
        self.legacy["custom"] = {"preserve": ["á", 0, False]}
        self.save(self.legacy)
        original = self.path.read_bytes()
        self.assertEqual(load_project_setup_config(str(self.path)), self.legacy)
        before = load_sync_config(self.path), load_related_prs_config(self.path)
        upgraded = migrate(self.legacy)
        self.assertEqual(upgraded, dict(self.legacy, schemaVersion=1, profile="core"))
        self.assertEqual(migrate(upgraded), upgraded)
        self.assertEqual(self.path.read_bytes(), original)
        self.save(upgraded)
        self.assertEqual((load_sync_config(self.path), load_related_prs_config(self.path)), before)

    def test_aggregate_cannot_be_a_legacy_pr_status_writer(self):
        self.save(self.core)
        self.assertTrue(load_sync_config(self.path)["syncProject"])
        self.save(self.config)
        result = load_sync_config(self.path)
        self.assertFalse(result["syncProject"])
        self.assertTrue(result["syncLabels"])
        self.assertTrue(load_manifest(self.path)["prAutomation"]["sync"]["syncProject"])

    def test_malformed_versioned_flags_are_not_truthy_strings(self):
        self.core["prAutomation"]["sync"]["enabled"] = "false"
        with self.assertRaisesRegex(ValueError, "sync.enabled"):
            validate_manifest(self.core)

    def test_legacy_pr_only_config_still_loads(self):
        self.save({"prAutomation": {"sync": {"enabled": False}}})
        self.assertFalse(load_sync_config(self.path)["enabled"])
        with self.assertRaisesRegex(ValueError, "missing"):
            load_manifest(self.path)

    def test_version_and_profile_are_deliberate(self):
        for version in [0, 2, None, True, "1", 1.0]:
            with self.subTest(version=version), self.assertRaises(ValueError):
                validate_manifest(dict(self.core, schemaVersion=version))
        for config in [dict(self.legacy, profile="aggregate"), dict(self.legacy, aggregate=self.definition),
                       dict(self.core, profile="other"), dict(self.core, profile="aggregate"),
                       dict(self.core, aggregate=self.definition), dict(self.core, defaults={"dryRun": "false"})]:
            with self.assertRaises(ValueError):
                validate_manifest(config)

    def test_ownership_requires_exact_project_repository_and_field(self):
        args = ("EXAMPLE/Web", "PVT_web", "status_web")
        result = resolve_ownership(self.config, *args)
        self.assertEqual(result["mapping"]["options"]["web_planned"], "summary_todo")
        self.assertEqual(result["destination"]["nodeId"], "PVT_summary")
        result["mapping"]["options"].clear()
        self.assertEqual(migrate(self.config), self.config)
        for params in [("another/web", "PVT_web", "status_web"), ("example/api", "PVT_web", "status_web"),
                       ("example/web", "PVT_summary", "status_summary"), ("example/web", "PVT_web", "manual"),
                       ("example/web", "pvt_web", "status_web")]:
            self.assertIsNone(resolve_ownership(self.config, *params))
        self.assertIsNone(resolve_ownership(self.legacy, *args))
        self.assertIsNone(resolve_ownership(self.core, *args))

    def test_conflicts_and_feedback_rejected(self):
        for path, value in [
            (("sources",), []), (("destination", "owner"), ""), (("destination", "number"), True),
            (("destination", "nodeId"), "PVT_web"), (("destination", "number"), 10),
            (("sources", 1, "project", "nodeId"), "PVT_web"),
            (("sources", 1, "project", "number"), 10),
            (("sources", 0, "repositories"), ["web"]), (("sources", 0, "repositories"), ["example/.."]),
            (("sources", 1, "repositories"), ["EXAMPLE/WEB"]),
            (("sources", 0, "repositories"), []), (("sources", 0, "fields"), []),
            (("sources", 0, "fields", 1, "to", "id"), "status_summary"),
            (("sources", 0, "fields", 1, "from", "id"), "status_web"),
            (("sources", 0, "fields", 0, "to", "type"), "text"),
            (("sources", 0, "fields", 0, "ownership"), "destination"),
            (("sources", 0, "fields", 0, "clear"), True),
            (("sources", 0, "fields", 0, "options"), {}),
            (("sources", 0, "fields", 0, "options"), {"a": " "}),
            (("sources", 0, "fields", 1, "options"), {"a": "b"}),
            (("sources", 0, "fields", 1, "typo"), "x"),
        ]:
            candidate = deepcopy(self.definition)
            cursor = candidate
            for key in path[:-1]:
                cursor = cursor[key]
            cursor[path[-1]] = value
            with self.subTest(path=path, value=value), self.assertRaisesRegex(ValueError, "aggregate"):
                migrate(self.legacy, candidate)

    def test_same_number_different_owner_and_disjoint_authorities_are_valid(self):
        self.definition["destination"].update(owner="other", number=10)
        self.definition["sources"][1]["repositories"] = ["other/web"]
        config = migrate(self.legacy, self.definition)
        self.assertIsNotNone(resolve_ownership(config, "other/web", "PVT_api", "due_api"))

    def test_target_field_type_must_be_consistent_across_sources(self):
        mapping = self.definition["sources"][1]["fields"][1]
        mapping["from"]["type"] = mapping["to"]["type"] = "number"
        with self.assertRaisesRegex(ValueError, "incompatible"):
            migrate(self.core, self.definition)

    def test_typed_mappings_require_explicit_clear_and_option_policy(self):
        for kind in ("iteration", "single_select", "text", "number", "date"):
            candidate = deepcopy(self.definition)
            for source in candidate["sources"]:
                field = source["fields"][0]
                field["from"]["type"] = field["to"]["type"] = kind
                field["clear"] = "when_source_empty"
                if kind not in ("iteration", "single_select"):
                    del field["options"]
            migrate(self.core, candidate)
            field.pop("options" if kind in ("iteration", "single_select") else "clear")
            with self.assertRaises(ValueError):
                migrate(self.core, candidate)

    def test_duplicate_json_keys_never_silently_change_authority(self):
        self.path.write_text('{"options":{"first":"a","first":"b"}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            load_manifest(self.path)

    def test_overflowing_json_floats_never_migrate(self):
        for invalid in ("1e999", "-1e999", "NaN", "Infinity", "-Infinity"):
            self.path.write_text(json.dumps(self.legacy)[:-1] + ', "custom": ' + invalid + '}', encoding="utf-8")
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "Invalid JSON number"):
                    load_manifest(self.path)
                output = io.StringIO()
                with redirect_stdout(output), self.assertRaises(SystemExit):
                    main(["config", "migrate", "--config", str(self.path)])
                self.assertEqual(output.getvalue(), "")
        with self.assertRaises(ValueError):
            migrate(dict(self.legacy, custom=float("inf")))

    def test_large_finite_float_survives_migration(self):
        self.path.write_text(json.dumps(self.legacy)[:-1] + ', "custom": 1e300}', encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["config", "migrate", "--config", str(self.path)]), 0)
        self.path.write_text(output.getvalue(), encoding="utf-8")
        self.assertEqual(load_manifest(self.path)["custom"], 1e300)

    def test_existing_ownership_cannot_be_replaced_by_migration(self):
        self.definition["destination"]["number"] = 90
        with self.assertRaisesRegex(ValueError, "replace"):
            migrate(self.config, self.definition)

    def test_invalid_ownership_stops_setup_and_pr_loaders_before_auth(self):
        self.config["aggregate"]["sources"][0]["fields"][0]["clear"] = "always"
        self.save(self.config)
        for loader in (load_sync_config, load_related_prs_config, load_manifest):
            with self.assertRaisesRegex(ValueError, "clear"):
                loader(self.path)
        with patch("project_setup.cli.require_client") as auth, patch("project_setup.cli.require_project_client") as projects:
            with self.assertRaisesRegex(SystemExit, "clear"):
                main(["apply", "--live", "--config", str(self.path), "--repo", "example/web"])
            auth.assert_not_called()
            projects.assert_not_called()

    def test_install_requires_explicit_input_before_creating_target(self):
        target = self.root / "new"
        self.save({"sources": []})
        for profile, path in [("core", EXAMPLE), ("aggregate", None), ("aggregate", self.path)]:
            with self.assertRaises(ValueError):
                install_repository(target, source=ROOT, profile=profile, aggregate_file=path)
            self.assertFalse(target.exists())

    def test_preserved_target_cannot_be_silently_switched(self):
        target = self.root / "existing"
        target.mkdir()
        existing = target / "project_setup.json"
        existing.write_text(json.dumps(self.legacy), encoding="utf-8")
        original = existing.read_bytes()
        with self.assertRaisesRegex(ValueError, "ownership differs"):
            install_repository(target, source=ROOT, profile="aggregate", aggregate_file=EXAMPLE)
        self.assertEqual(existing.read_bytes(), original)
        self.assertEqual(list(target.iterdir()), [existing])

    def test_cli_json_is_offline_and_reproducible(self):
        self.save(self.legacy)
        with patch("project_setup.github.GitHubClient.request_json") as api:
            for _ in range(2):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(["config", "migrate", "--config", str(self.path),
                                           "--aggregate-file", str(EXAMPLE)]), 0)
                self.assertEqual(json.loads(output.getvalue()), self.config)
            api.assert_not_called()
            self.assertEqual(load_manifest(self.path), self.legacy)
