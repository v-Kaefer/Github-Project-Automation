from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .lifecycle import live_event
from .github import GitHubClient, get_project_pat, require_client
from .pr_project_sync import sync_pull_request_project_status
from .pr_sync import (
    apply_pr_sync,
    context_from_event,
    is_permission_error,
    is_same_repository,
    load_sync_config,
    project_number_from_value,
    project_status_for_context,
    resolve_pull_request_event,
)
from .project_lookup import resolve_project_number
from .promotion_sync import apply_promotion_sync
from .related_prs import is_promotion_context


def load_event(path: str | os.PathLike[str]) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def apply_routed_pr_sync(
    client: GitHubClient,
    repo: str,
    event: dict,
    *,
    config_path: str | os.PathLike[str] = "project_setup.json",
    project_client: GitHubClient | None = None,
    project_number: int | None = None,
    owner: str | None = None,
    dry_run: bool = False,
    discover_project: bool = False,
) -> int:
    sync_config = load_sync_config(config_path)
    if not sync_config.get("enabled", True):
        print("PR Sync is disabled by project_setup.json.")
        return 0
    if sync_config.get("lifecycleVersion"):
        event = live_event(client, repo, event, allow_foreign_head=True)
        ctx = context_from_event(event.payload())
    else:
        event = resolve_pull_request_event(event, client=client, repo=repo)
        ctx = context_from_event(event)
    if not is_same_repository(ctx, repo):
        print("Skipping PR Sync because the head repository could not be verified.")
        return 0

    if discover_project and sync_config.get("syncProject", True):
        project_number, resolution = resolve_project_number(
            project_client, repo, project_number_from_value(project_number),
            config_path=config_path, owner=owner, owner_type=os.getenv("PROJECT_SETUP_OWNER_TYPE"),
        )
        if project_number is not None:
            print(f"Project v2 #{project_number}: {resolution}.")
        elif project_client is not None:
            print(f"Project v2 auto-discovery skipped: {resolution}.")

    if is_promotion_context(ctx, config_path):
        return apply_promotion_sync(
            client,
            repo,
            event,
            config_path=config_path,
            project_client=project_client,
            project_number=project_number,
            owner=owner,
            dry_run=dry_run,
        )

    result = apply_pr_sync(
        client,
        repo,
        event,
        sync_config,
        project_client=project_client,
        project_number=project_number,
        owner=owner,
        dry_run=dry_run,
    )
    if result != 0:
        return result

    # Implementation Sync keeps the linked task as a Project item, and the
    # router additionally makes the PR itself a Project item so GitHub's
    # native Projects sidebar reflects the active review lifecycle.
    if not sync_config.get("syncProject", True) or project_number is None or project_client is None:
        return result

    pr_issue = client.get_issue(repo, ctx.number)
    try:
        note = sync_pull_request_project_status(
            project_client,
            repo,
            ctx,
            pr_issue,
            project_number,
            project_status_for_context(ctx, sync_config),
            sync_config,
            owner=owner,
            dry_run=dry_run,
        )
        print(f"Implementation PR Project v2: {note}")
    except Exception as exc:
        if not is_permission_error(exc):
            raise
        print(f"Implementation PR Project v2 not synchronized: token lacks permission ({exc}).")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Route PR Sync between implementation and promotion contexts")
    parser.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY"))
    parser.add_argument("--event-path", default=os.getenv("GITHUB_EVENT_PATH"))
    parser.add_argument("--config", default=os.getenv("PROJECT_SETUP_CONFIG", "project_setup.json"))
    parser.add_argument("--project-number", type=int)
    parser.add_argument("--owner")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.repo:
        raise SystemExit("Missing --repo or GITHUB_REPOSITORY")
    if not args.event_path:
        raise SystemExit("Missing --event-path or GITHUB_EVENT_PATH")

    config = load_sync_config(args.config)
    if not config.get("enabled", True):
        print("PR Sync is disabled by project_setup.json.")
        return 0
    client = require_client(args.repo)
    project_client = None
    if config.get("syncProject", True):
        if client.source == "github-app":
            project_client = client
        elif project_pat := get_project_pat():
            project_client = GitHubClient(project_pat)

    return apply_routed_pr_sync(
        client,
        args.repo,
        load_event(args.event_path),
        config_path=args.config,
        project_client=project_client,
        project_number=args.project_number,
        owner=args.owner,
        dry_run=args.dry_run,
        discover_project=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
