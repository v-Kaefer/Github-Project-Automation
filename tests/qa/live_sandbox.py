from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import tempfile
import urllib.parse

from live_helpers import delete_project, sandbox_client
from project_setup.github import API_BASE, GitHubClient, split_repo
from project_setup.labels import sync_labels
from project_setup.milestones import sync_milestones
from project_setup.project import create_project, list_project_fields, resolve_owner_type, sync_project
from project_setup.project_lookup import list_owner_projects


QA_LABEL_PREFIX = "qa:run-"
QA_MILESTONE_PREFIX = "QA-"
QA_PROJECT_PREFIX = "QA validation "


def write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def find_label(client: GitHubClient, repo: str, name: str) -> list[dict]:
    return [label for label in client.paginated(f"{API_BASE}/repos/{repo}/labels") if label.get("name") == name]


def find_milestone(client: GitHubClient, repo: str, title: str) -> list[dict]:
    return [
        milestone
        for milestone in client.paginated(f"{API_BASE}/repos/{repo}/milestones?state=all")
        if milestone.get("title") == title
    ]


def delete_label(client: GitHubClient, repo: str, name: str) -> None:
    encoded = urllib.parse.quote(name, safe="")
    client.request_json("DELETE", f"{API_BASE}/repos/{repo}/labels/{encoded}")


def delete_milestone(client: GitHubClient, repo: str, number: int) -> None:
    client.request_json("DELETE", f"{API_BASE}/repos/{repo}/milestones/{number}")


def cleanup_stale_resources(
    client: GitHubClient,
    repo: str,
    owner: str,
    owner_type: str,
    *,
    keep_label: str,
    keep_milestone: str,
    keep_project: str,
) -> list[str]:
    """Delete only GPA-owned Q.A resources left by older interrupted runs."""
    errors: list[str] = []
    deleted = {"projects": 0, "milestones": 0, "labels": 0}

    for project in list_owner_projects(client, owner, owner_type=owner_type):
        title = str(project.get("title") or "")
        if not title.startswith(QA_PROJECT_PREFIX) or title == keep_project:
            continue
        try:
            delete_project(client, str(project["id"]))
            deleted["projects"] += 1
        except Exception as exc:
            errors.append(f"stale project `{title}`: {exc}")

    for milestone in client.paginated(f"{API_BASE}/repos/{repo}/milestones?state=all"):
        title = str(milestone.get("title") or "")
        if not title.startswith(QA_MILESTONE_PREFIX) or title == keep_milestone:
            continue
        try:
            delete_milestone(client, repo, int(milestone["number"]))
            deleted["milestones"] += 1
        except Exception as exc:
            errors.append(f"stale milestone `{title}`: {exc}")

    for label in client.paginated(f"{API_BASE}/repos/{repo}/labels"):
        name = str(label.get("name") or "")
        if not name.startswith(QA_LABEL_PREFIX) or name == keep_label:
            continue
        try:
            delete_label(client, repo, name)
            deleted["labels"] += 1
        except Exception as exc:
            errors.append(f"stale label `{name}`: {exc}")

    print(
        "stale_cleanup="
        f"projects:{deleted['projects']},milestones:{deleted['milestones']},labels:{deleted['labels']}"
    )
    return errors


def cleanup_resources(
    client: GitHubClient,
    repo: str,
    owner: str,
    owner_type: str,
    *,
    label_name: str,
    milestone_title: str,
    project_id: str | None,
    milestone_number: int | None,
) -> list[str]:
    errors: list[str] = []

    try:
        if project_id:
            delete_project(client, project_id)
            projects = list_owner_projects(client, owner, owner_type=owner_type)
            if any(project["id"] == project_id for project in projects):
                raise RuntimeError("Project still exists after deleteProjectV2")
            print("cleanup_project=passed")
    except Exception as exc:
        errors.append(f"project: {exc}")

    try:
        cleanup_milestone_number = milestone_number
        if cleanup_milestone_number is None:
            matches = find_milestone(client, repo, milestone_title)
            cleanup_milestone_number = int(matches[0]["number"]) if matches else None
        if cleanup_milestone_number is not None:
            delete_milestone(client, repo, cleanup_milestone_number)
            if find_milestone(client, repo, milestone_title):
                raise RuntimeError("Milestone still exists after deletion")
            print("cleanup_milestone=passed")
    except Exception as exc:
        errors.append(f"milestone: {exc}")

    try:
        if find_label(client, repo, label_name):
            delete_label(client, repo, label_name)
        if find_label(client, repo, label_name):
            raise RuntimeError("Label still exists after deletion")
        print("cleanup_label=passed")
    except Exception as exc:
        errors.append(f"label: {exc}")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Run live, self-cleaning Q.A tests against a dedicated GitHub sandbox")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()

    client = sandbox_client(args.repo)
    owner, _ = split_repo(args.repo)
    owner_type = resolve_owner_type(client, owner)
    suffix = re.sub(r"[^A-Za-z0-9_.-]+", "-", args.run_id).strip("-")[:40] or "manual"
    label_name = f"{QA_LABEL_PREFIX}{suffix}"
    milestone_title = f"{QA_MILESTONE_PREFIX}{suffix}"
    project_title = f"{QA_PROJECT_PREFIX}{suffix}"
    created_project_id: str | None = None
    created_milestone_number: int | None = None
    primary_error: Exception | None = None

    print(f"sandbox_repository={args.repo}")
    print(f"sandbox_owner_type={owner_type}")
    print(f"qa_run_id={suffix}")

    stale_errors = cleanup_stale_resources(
        client,
        args.repo,
        owner,
        owner_type,
        keep_label=label_name,
        keep_milestone=milestone_title,
        keep_project=project_title,
    )
    if stale_errors:
        raise RuntimeError("Q.A stale cleanup failed before creating new resources: " + "; ".join(stale_errors))

    try:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            labels_file = root / "labels.json"
            milestones_file = root / "milestones.json"
            project_file = root / "project.json"

            write_json(
                labels_file,
                [{"name": label_name, "color": "6f42c1", "description": "Q.A first pass"}],
            )
            sync_labels(client, args.repo, str(labels_file), dry_run=False)
            labels = find_label(client, args.repo, label_name)
            if len(labels) != 1 or labels[0].get("description") != "Q.A first pass":
                raise RuntimeError("Label creation verification failed")

            write_json(
                labels_file,
                [{"name": label_name, "color": "6f42c1", "description": "Q.A verified update"}],
            )
            sync_labels(client, args.repo, str(labels_file), dry_run=False)
            sync_labels(client, args.repo, str(labels_file), dry_run=False)
            labels = find_label(client, args.repo, label_name)
            if len(labels) != 1 or labels[0].get("description") != "Q.A verified update":
                raise RuntimeError("Label update/idempotency verification failed")
            print("label_idempotency=passed")

            write_json(
                milestones_file,
                [{"title": milestone_title, "description": "Q.A first pass"}],
            )
            sync_milestones(client, args.repo, str(milestones_file), dry_run=False)
            milestones = find_milestone(client, args.repo, milestone_title)
            if len(milestones) != 1:
                raise RuntimeError("Milestone creation verification failed")
            created_milestone_number = int(milestones[0]["number"])

            write_json(
                milestones_file,
                [{"title": milestone_title, "description": "Q.A verified update"}],
            )
            sync_milestones(client, args.repo, str(milestones_file), dry_run=False)
            sync_milestones(client, args.repo, str(milestones_file), dry_run=False)
            milestones = find_milestone(client, args.repo, milestone_title)
            if len(milestones) != 1 or milestones[0].get("description") != "Q.A verified update":
                raise RuntimeError("Milestone update/idempotency verification failed")
            print("milestone_idempotency=passed")

            write_json(
                project_file,
                {
                    "name": project_title,
                    "fields": [
                        {"name": "QA Text", "type": "text"},
                        {"name": "QA Status", "type": "single_select", "options": ["Ready", "Done"]},
                    ],
                },
            )
            project = create_project(client, args.repo, str(project_file), dry_run=False, owner_type=owner_type)
            created_project_id = project["id"]

            sync_project(
                client,
                args.repo,
                str(project_file),
                int(project["number"]),
                owner=owner,
                issue_state="open",
                dry_run=False,
                owner_type=owner_type,
            )
            sync_project(
                client,
                args.repo,
                str(project_file),
                int(project["number"]),
                owner=owner,
                issue_state="open",
                dry_run=False,
                owner_type=owner_type,
            )
            fields = list_project_fields(client, created_project_id)
            qa_text = [field for field in fields if field.get("name") == "QA Text"]
            qa_status = [field for field in fields if field.get("name") == "QA Status"]
            if len(qa_text) != 1 or len(qa_status) != 1:
                raise RuntimeError("Project field idempotency verification failed")
            print("project_v2_idempotency=passed")
    except Exception as exc:
        primary_error = exc

    cleanup_errors = cleanup_resources(
        client,
        args.repo,
        owner,
        owner_type,
        label_name=label_name,
        milestone_title=milestone_title,
        project_id=created_project_id,
        milestone_number=created_milestone_number,
    )

    if primary_error:
        if cleanup_errors:
            print("warning: cleanup also failed: " + "; ".join(cleanup_errors))
        raise primary_error
    if cleanup_errors:
        raise RuntimeError("Q.A cleanup failed: " + "; ".join(cleanup_errors))

    print("qa_live_validation=passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
