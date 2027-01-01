from __future__ import annotations

from dataclasses import dataclass
import os
import re
from typing import Any

from .lifecycle import live_event, phase, vacant_labels
from .github import API_BASE, GitHubClient
from .pr_project_sync import sync_pull_request_project_status
from .pr_sync import (
    PullRequestContext,
    add_assignees,
    add_labels,
    upsert_sync_comment,
    context_from_event,
    is_permission_error,
    is_same_repository,
    issue_assignee_logins,
    issue_label_names,
    issue_milestone_number,
    load_sync_config,
    project_status_for_context,
)
from .related_prs import (
    RELATED_PRS_MARKER,
    _promotion_link_marker,
    _render_promotion_link,
    normalize_header,
    sections_from_body,
    is_promotion_context,
    load_related_prs_config,
    pr_numbers_from_body_sections,
)


@dataclass(frozen=True)
class PromotionMetadata:
    labels: list[str]
    label_conflicts: list[str]
    assignees: list[str]
    milestone_number: int | None
    milestone_title: str | None
    milestone_conflict: str | None


def _has_complete_labels(item: dict[str, Any]) -> bool:
    labels = item.get("labels")
    return isinstance(labels, list) and all(
        isinstance(label, dict) and isinstance(label.get("name"), str) and label["name"]
        for label in labels
    )


def _label_values(item: dict[str, Any], prefix: str) -> list[str]:
    if not _has_complete_labels(item):
        return []
    return sorted(name for name in issue_label_names(item) if name.startswith(prefix))


def aggregate_promotion_metadata(
    related_items: list[dict[str, Any]],
    label_prefixes: list[str],
) -> PromotionMetadata:
    labels: list[str] = []
    label_conflicts: list[str] = []

    for prefix in label_prefixes:
        per_item = [_label_values(item, prefix) for item in related_items]
        if per_item and all(not values for values in per_item):
            continue
        if per_item and all(len(values) == 1 for values in per_item):
            values = {values[0] for values in per_item}
            if len(values) == 1:
                labels.append(next(iter(values)))
                continue
        if per_item:
            rendered = ", ".join("/".join(values) if values else "missing" for values in per_item)
            label_conflicts.append(f"{prefix} [{rendered}]")

    assignees: list[str] = []
    seen_assignees: set[str] = set()
    for item in related_items:
        for login in issue_assignee_logins(item):
            if login not in seen_assignees:
                seen_assignees.add(login)
                assignees.append(login)

    milestone_numbers = [issue_milestone_number(item) for item in related_items]
    milestone_number: int | None = None
    milestone_title: str | None = None
    milestone_conflict: str | None = None
    if milestone_numbers and all(number is None for number in milestone_numbers):
        pass
    elif milestone_numbers and milestone_numbers[0] is not None and all(
        number == milestone_numbers[0] for number in milestone_numbers
    ):
        milestone_number = milestone_numbers[0]
        milestone = related_items[0].get("milestone") or {}
        milestone_title = str(milestone.get("title") or "") or None
    elif milestone_numbers:
        rendered = ", ".join(str(number) if number is not None else "missing" for number in milestone_numbers)
        milestone_conflict = f"related PR milestones disagree [{rendered}]"

    return PromotionMetadata(
        labels=labels,
        label_conflicts=label_conflicts,
        assignees=assignees,
        milestone_number=milestone_number,
        milestone_title=milestone_title,
        milestone_conflict=milestone_conflict,
    )


def sync_promotion_native_metadata(
    client: GitHubClient,
    repo: str,
    ctx: PullRequestContext,
    pr_issue: dict[str, Any],
    metadata: PromotionMetadata,
    config: dict[str, Any],
    *,
    dry_run: bool = False,
) -> list[str]:
    notes: list[str] = []

    if config.get("syncLabels", True) and not _has_complete_labels(pr_issue):
        notes.append("labels=unchanged (incomplete PR data)")
    elif config.get("syncLabels", True) and config.get("lifecycleVersion"):
        missing = vacant_labels(metadata.labels, issue_label_names(pr_issue), config["labelPrefixes"])
        if missing and not dry_run:
            add_labels(client, repo, ctx.number, missing)
        notes.append("labels=seed empty families only")
    elif config.get("syncLabels", True):
        # PUT replaces the full list. Only a family with a unanimous value
        # authorizes replacing its previous value on the promotion PR.
        prefixes = tuple(
            prefix for prefix in config.get("labelPrefixes", [])
            if any(label.startswith(prefix) for label in metadata.labels)
        )
        existing = issue_label_names(pr_issue)
        retained = {name for name in existing if not name.startswith(prefixes)}
        target = sorted(retained.union(metadata.labels))
        if set(target) != existing:
            if dry_run:
                print(f"[DRY-RUN] Would set promotion PR #{ctx.number} labels: {', '.join(target) or '(none)'}")
            else:
                client.request_json(
                    "PUT",
                    f"{API_BASE}/repos/{repo}/issues/{ctx.number}/labels",
                    {"labels": target},
                )
        if metadata.labels:
            notes.append("labels=" + ", ".join(f"`{name}`" for name in metadata.labels))
        elif metadata.label_conflicts:
            notes.append("labels=unchanged (no consensus)")
        else:
            notes.append("labels=unchanged (no source labels)")

    if config.get("syncMilestone", True):
        current = issue_milestone_number(pr_issue)
        desired = metadata.milestone_number
        if "milestone" not in pr_issue or (pr_issue["milestone"] is not None and current is None):
            notes.append("milestone=unchanged (incomplete PR data)")
        elif config.get("lifecycleVersion") and current is not None and desired != current:
            notes.append("milestone=unchanged (existing selection)")
        elif desired is None:
            reason = "no consensus" if metadata.milestone_conflict else "no source milestone"
            notes.append(f"milestone=unchanged ({reason})")
        else:
            if desired != current:
                if dry_run:
                    print(f"[DRY-RUN] Would set promotion PR #{ctx.number} milestone to {desired}")
                else:
                    client.update_issue(repo, ctx.number, {"milestone": desired})
            notes.append(f"milestone=`{metadata.milestone_title or f'#{desired}'}`")

    if config.get("syncAssignees", True):
        current_assignees = set(issue_assignee_logins(pr_issue))
        missing = [login for login in metadata.assignees if login not in current_assignees]
        if missing:
            if dry_run:
                print(f"[DRY-RUN] Would assign promotion PR #{ctx.number} to {', '.join(missing)}")
            else:
                add_assignees(client, repo, ctx.number, missing)
        notes.append(
            "assignees=" + (", ".join(f"`{login}`" for login in metadata.assignees) if metadata.assignees else "none")
        )

    return notes


def sync_promotion_project_status(
    project_client: GitHubClient,
    repo: str,
    ctx: PullRequestContext,
    pr_issue: dict[str, Any],
    project_number: int,
    desired_status: str,
    config: dict[str, Any],
    *,
    owner: str | None = None,
    dry_run: bool = False,
) -> str:
    return sync_pull_request_project_status(
        project_client, repo, ctx, pr_issue, project_number, desired_status, config,
        owner=owner, dry_run=dry_run, label="promotion PR",
    )


def _render_summary(
    ctx: PullRequestContext,
    state: str,
    related_numbers: list[int],
    metadata: PromotionMetadata,
    metadata_notes: list[str],
    project_note: str,
) -> str:
    lines = [
        RELATED_PRS_MARKER,
        "## Promotion Sync",
        "",
        f"- Promotion: `{ctx.head_ref} -> {ctx.base_ref}`",
        f"- State: `{state}`",
        "- Related PRs:",
        *[f"  - #{number}" for number in related_numbers],
        "- Native metadata:",
        *[f"  - {note}" for note in metadata_notes],
    ]
    for conflict in metadata.label_conflicts:
        lines.append(f"  - label conflict: `{conflict}`")
    if metadata.milestone_conflict:
        lines.append(f"  - milestone conflict: `{metadata.milestone_conflict}`")
    lines.append(f"- Project v2: {project_note}")
    return "\n".join(lines)


def _local_related_pr_numbers(body: str, sections: list[str]) -> list[int]:
    """Only the explicit reference at the start of a row is authority.

    Autofill writes '- #123 - title'; titles are arbitrary text, not references.
    Do not interpret qualified references, URLs or a second token as a local PR.
    """
    parsed = sections_from_body(body)
    numbers: dict[int, None] = {}
    for section in sections:
        for line in parsed.get(normalize_header(section), []):
            if not line.strip():
                continue
            match = re.fullmatch(r"\s*(?:[-*+]\s+)?#([1-9][0-9]{0,14})(?:\s+[-\u2013\u2014]\s+.*)?\s*", line)
            if not match:
                raise ValueError("Use only local #numbers in Related PRs")
            numbers[int(match[1])] = None
    return list(numbers)


def apply_promotion_sync(
    client: GitHubClient,
    repo: str,
    event: dict[str, Any],
    *,
    config_path: str | os.PathLike[str] = "project_setup.json",
    project_client: GitHubClient | None = None,
    project_number: int | None = None,
    owner: str | None = None,
    dry_run: bool = False,
) -> int:
    sync_config = load_sync_config(config_path)
    if not sync_config.get("enabled", True):
        return 0
    lifecycle = sync_config.get("lifecycleVersion") == 1
    if lifecycle:
        event = live_event(client, repo, event).payload()
    ctx = context_from_event(event, client=client, repo=repo)
    if not is_same_repository(ctx, repo) or not is_promotion_context(ctx, config_path):
        return 0

    related_config = load_related_prs_config(config_path)
    section_names = [str(item) for item in related_config.get("bodySections", [])]
    related_numbers = (_local_related_pr_numbers(ctx.body, section_names) if lifecycle
                       else pr_numbers_from_body_sections(ctx.body, section_names))
    if not related_numbers:
        print(f"Promotion Sync: PR #{ctx.number} has no Related PRs context.")
        return 1

    if lifecycle:
        if ctx.number in related_numbers:
            raise ValueError("Self-referencing promotion")
        for number in related_numbers:
            live_event(client, repo, {"pull_request": {"number": number}})
    related_items = [client.get_issue(repo, number) for number in related_numbers]
    metadata = aggregate_promotion_metadata(
        related_items,
        [str(value) for value in sync_config.get("labelPrefixes", [])],
    )
    pr_issue = client.get_issue(repo, ctx.number)
    cancelled = lifecycle and ctx.action == "closed" and not ctx.merged
    metadata_notes = ["unchanged after cancellation"] if cancelled else sync_promotion_native_metadata(
        client,
        repo,
        ctx,
        pr_issue,
        metadata,
        sync_config,
        dry_run=dry_run,
    )

    desired_status = project_status_for_context(ctx, sync_config)
    if not sync_config.get("syncProject", True):
        project_note = "disabled by configuration."
    elif project_number is None:
        project_note = "skipped because `PROJECT_SETUP_PROJECT_NUMBER` is not configured."
    elif project_client is None:
        project_note = "skipped because `PROJECT_SETUP_PAT` is not configured."
    else:
        try:
            project_note = sync_promotion_project_status(
                project_client,
                repo,
                ctx,
                pr_issue,
                project_number,
                desired_status,
                sync_config,
                owner=owner,
                dry_run=dry_run,
            )
        except Exception as exc:
            if not is_permission_error(exc):
                raise
            project_note = f"not synchronized: Project token lacks permission ({exc})."

    state = "merged" if ctx.action == "closed" and ctx.merged else "planned"
    marker = _promotion_link_marker(ctx.base_ref)
    if lifecycle:
        state = "cancelled" if cancelled else phase(event["pull_request"])
        # Concurrent promotions to one stage must not replace each other's backlinks.
        marker = _promotion_link_marker(f"{ctx.base_ref}-{ctx.number}")
    backlink = _render_promotion_link(ctx, state).replace(_promotion_link_marker(ctx.base_ref), marker, 1)
    for number in related_numbers:
        upsert_sync_comment(client, repo, number, backlink, marker=marker, dry_run=dry_run)

    upsert_sync_comment(
        client,
        repo,
        ctx.number,
        _render_summary(ctx, state, related_numbers, metadata, metadata_notes, project_note),
        marker=RELATED_PRS_MARKER,
        dry_run=dry_run,
    )
    return 0
