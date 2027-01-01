from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from project_setup import __version__
from project_setup.cli import main
from project_setup.pr_sync import load_sync_config
from project_setup.runner import load_project_setup_config


ROOT = Path(__file__).resolve().parents[1]


class ReleaseContractTests(unittest.TestCase):
    def test_source_package_and_template_versions_agree(self):
        with (ROOT / "pyproject.toml").open("rb") as package:
            version = tomllib.load(package)["project"]["version"]
        manifest = load_project_setup_config(str(ROOT / "project_setup.json"))
        self.assertEqual((__version__, manifest["version"]), (version, version))

    def test_legacy_manifest_still_previews_without_credentials_or_migration(self):
        legacy = {
            "version": "0.2.1",
            "labelsFile": str(ROOT / "config/project/labels.json"),
            "milestonesFile": str(ROOT / "config/project/milestones.json"),
            "projectDefinitionFile": str(ROOT / "config/project/project-definition.json"),
            "backlogManifestFile": str(ROOT / "config/stories/backlog-manifest.json"),
            "defaults": {"dryRun": True, "runProjectCreation": False, "runIssueGeneration": False},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "project_setup.json"
            path.write_text(json.dumps(legacy), encoding="utf-8")
            original = path.read_bytes()
            output = io.StringIO()
            with (
                patch("project_setup.cli.load_env_file"),
                patch("project_setup.cli.require_client") as repository_client,
                patch("project_setup.cli.require_project_client") as project_client,
                patch("project_setup.github.GitHubClient.request_json") as request,
                redirect_stdout(output),
            ):
                result = main(["apply", "--repo", "example/legacy", "--config", str(path)])
            self.assertEqual(result, 0)
            self.assertIn("Sync labels", output.getvalue())
            self.assertIn("Sync milestones", output.getvalue())
            self.assertIn("[DRY-RUN]", output.getvalue())
            repository_client.assert_not_called()
            project_client.assert_not_called()
            request.assert_not_called()
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(
                load_sync_config(path)["promotionPaths"],
                [{"head": "develop", "base": "Q.A"}, {"head": "Q.A", "base": "main"}],
            )
