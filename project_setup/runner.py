from __future__ import annotations

from .github import GitHubClient
from .issues import generate_issues, validate_backlog
from .manifest import load_manifest
from .labels import sync_labels
from .milestones import sync_milestones
from .project import create_project


def load_project_setup_config(path: str) -> dict:
    return load_manifest(path)


def run_project_setup(
    client: GitHubClient,
    repo: str,
    config: dict,
    *,
    dry_run: bool,
    run_labels: bool,
    run_milestones: bool,
    run_project_creation: bool,
    run_issue_generation: bool,
    link_subissues: bool,
    owner_type: str | None = None,
) -> None:
    if run_issue_generation:
        validate_backlog(config["backlogManifestFile"])
    if run_labels:
        print("==> Sync labels")
        sync_labels(client, repo, config["labelsFile"], dry_run=dry_run)
    if run_milestones:
        print("==> Sync milestones")
        sync_milestones(client, repo, config["milestonesFile"], dry_run=dry_run)
    if run_project_creation:
        print("==> Create Project v2")
        create_project(
            client,
            repo,
            config["projectDefinitionFile"],
            dry_run=dry_run,
            owner_type=owner_type,
        )
    if run_issue_generation:
        print("==> Generate issues and tasks")
        generate_issues(
            None if dry_run else client,
            repo,
            config["backlogManifestFile"],
            dry_run=dry_run,
            link_subissues=link_subissues and not dry_run,
        )
    print("Project setup finished.")
