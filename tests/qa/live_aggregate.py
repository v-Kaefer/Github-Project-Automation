"""Live two-repository aggregate gate using dedicated pre-provisioned issue fixtures.

Never create issues or modify existing issue metadata. Only Projects created in
this invocation are changed/deleted; an ambiguous create is never cleaned up by
title guessing. Requires a protected environment and explicit sandbox config.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import time
import uuid
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from live_helpers import delete_project
from project_setup.aggregate import reconcile
from project_setup.aggregate_api import Board
from project_setup.cross_repo import canonical_repo
from project_setup.github import API_BASE, GitHubClient
from project_setup.manifest import load_manifest, migrate
from project_setup.project import create_field, list_project_fields, owner_node, resolve_owner_type
from project_setup.project_lookup import list_owner_projects

MARKER = "gpa:qa-fixture"


def scope(source, repo_a, repo_b, number_a, number_b):
    original = canonical_repo(source)
    repos = [canonical_repo(repo_a), canonical_repo(repo_b)]
    if original in repos or len(set(repos)) != 2:
        raise ValueError("Use two distinct dedicated sandbox repositories, neither the GPA repository")
    if len({r.split("/")[0] for r in repos}) != 1:
        raise ValueError("Sandbox repositories must have the same owner")
    nums = [number_a, number_b]
    if any(type(n) is not int or n < 1 for n in nums):
        raise ValueError("Each sandbox needs an explicit positive fixture issue number")
    return list(zip(repos, nums))


def validate_fixtures(client, fixtures):
    verified = []
    for repo, number in fixtures:
        info = client.request_json("GET", f"{API_BASE}/repos/{repo}")
        issue = client.get_issue(repo, number)
        if (str(info.get("full_name", "")).casefold() != repo or info.get("archived") is not False
                or info.get("fork") is not False or issue.get("number") != number
                or str(issue.get("repository_url", "")).casefold() != f"{API_BASE}/repos/{repo}".casefold()
                or "pull_request" in issue or issue.get("state") != "open"
                or not isinstance(issue.get("node_id"), str) or not issue["node_id"]
                or MARKER not in {str(label.get("name", "")).casefold()
                                  for label in (issue.get("labels") or []) if isinstance(label, dict)}):
            raise ValueError("Sandbox repository or explicit open QA fixture issue could not be verified")
        verified.append((repo, issue["node_id"]))
    if len({node for _, node in verified}) != 2:
        raise ValueError("Fixture issues must be distinct")
    return verified


def create_board(client, owner, title, created):
    response = client.graphql("""mutation CreateQA($owner:ID!, $title:String!) {
      createProjectV2(input:{ownerId:$owner,title:$title}) { projectV2 { id number title } }
    }""", {"owner": owner_node(client, owner), "title": title})
    project = (response.get("createProjectV2") or {}).get("projectV2") or {}
    node = project.get("id")
    if not isinstance(node, str) or not node:
        raise RuntimeError("Ambiguous QA Project create; inspect sandbox, do not guess a cleanup ID")
    created.append(node)
    if project.get("title") != title or type(project.get("number")) is not int:
        raise RuntimeError("Unexpected QA Project identity")
    return {"nodeId": node, "owner": owner, "number": project["number"]}


def field(client, board, name):
    create_field(client, board["nodeId"], {"name": name, "type": "text"})
    matches = [f for f in list_project_fields(client, board["nodeId"], refresh=True)
               if f.get("name") == name and f.get("dataType") == "TEXT"]
    if len(matches) != 1:
        raise RuntimeError("QA text field was not created uniquely")
    return matches[0]["id"]


def assign(board, project, item, node, key, before, after):
    board.assign(project, item, node, {"field": key, "kind": "text", "before": before, "after": after})


READBACK_DELAYS = (0, 1, 2, 4, 4, 4, 4)


def wait_readback(read, predicate, failure):
    """Bounded read-only convergence; never replay a successful mutation."""
    for delay in READBACK_DELAYS:
        if delay:
            time.sleep(delay)
        value = read()
        if predicate(value):
            return value
    raise RuntimeError(failure)


def exercise(client, verified, run_id, created):
    owner = verified[0][0].split("/")[0]
    plans = [create_board(client, owner, f"QA aggregate {run_id} {role}", created)
             for role in ("source-a", "source-b", "destination")]
    sources, target = plans[:2], plans[2]
    target_id = target["nodeId"]
    dest_field = field(client, target, "GPA QA projected")
    manual = field(client, target, "GPA QA unmanaged")
    board = Board(client)
    source_specs = []
    originals = {}
    for index, ((repo, node), source) in enumerate(zip(verified, sources)):
        source_id = source["nodeId"]
        key = field(client, source, "GPA QA source")
        item = board.add(source_id, node)
        value = f"source-{index}"
        assign(board, source_id, item, node, key, None, value)
        wait_readback(lambda: board.items(source_id, node),
                      lambda rows: rows.get(node, {}).get("values", {}).get(key) == value,
                      "Source field readback failed")
        originals[node] = (source_id, item, key, value)
        source_specs.append({"project": source, "repositories": [repo], "fields": [{
            "from": {"id": key, "type": "text"}, "to": {"id": dest_field, "type": "text"},
            "ownership": "source", "clear": "preserve",
        }]})
    config = migrate(load_manifest(ROOT / "project_setup.json"), {"destination": target, "sources": source_specs})
    preview = reconcile(config, board)
    if preview["writes"] != 0 or len(preview["changes"]) != 2 or preview["conflicts"]:
        raise RuntimeError("Unexpected two-repository dry-run")
    applied = reconcile(config, board, confirm=preview["plan_id"])
    if applied["writes"] != 4:
        raise RuntimeError("Expected two memberships and two field writes")
    rows = wait_readback(lambda: board.items(target_id),
                         lambda rows: set(rows) == set(originals) and all(
                             rows[node]["values"].get(dest_field) == row[3] for node, row in originals.items()),
                         "Aggregate readback failed")
    node = verified[0][1]
    target_item = rows[node]["id"]
    assign(board, target_id, target_item, node, manual, None, "human-preserved")
    wait_readback(lambda: board.items(target_id, node),
                  lambda rows: rows.get(node, {}).get("values", {}).get(manual) == "human-preserved",
                  "Unmanaged field readback failed")
    again = reconcile(config, board)
    if again["changes"] or again["conflicts"] or reconcile(config, board, confirm=again["plan_id"])["writes"]:
        raise RuntimeError("Second reconciliation did not preserve unmanaged fields or was not idempotent")
    source_id, source_item, source_key, value = originals[node]
    assign(board, source_id, source_item, node, source_key, value, "updated")
    wait_readback(lambda: board.items(source_id, node),
                  lambda rows: rows.get(node, {}).get("values", {}).get(source_key) == "updated",
                  "Targeted source field readback failed")
    targeted = reconcile(config, board, content=node)
    if len(targeted["changes"]) != 1 or targeted["conflicts"]:
        raise RuntimeError("Unexpected targeted refresh")
    if reconcile(config, board, content=node, confirm=targeted["plan_id"])["writes"] != 1:
        raise RuntimeError("Expected one targeted field write")
    wait_readback(lambda: board.items(target_id, node),
                  lambda rows: rows.get(node, {}).get("values", {}).get(dest_field) == "updated"
                  and rows.get(node, {}).get("values", {}).get(manual) == "human-preserved",
                  "Targeted update failed or unmanaged value was overwritten")
    client.graphql("""mutation ArchiveQA($project:ID!, $item:ID!) {
        archiveProjectV2Item(input:{projectId:$project,itemId:$item}) { item { id } }
    }""", {"project": target_id, "item": target_item})
    for select in (None, node):
        wait_readback(lambda: board.items(target_id, select),
                      lambda rows: rows.get(node, {}).get("archived") is True,
                      "Archived destination readback failed")
    full = reconcile(config, board)
    single = reconcile(config, board, content=node)
    expected = [node, "archived or conflicting destination"]
    if expected not in full["conflicts"] or expected not in single["conflicts"] or any(
            change["content"] == node for change in full["changes"] + single["changes"]):
        raise RuntimeError("Archived destination not consistently protected")
    print("aggregate_live_two_repositories=passed")


def run(client, source, repo_a, repo_b, issue_a, issue_b, run_id):
    fixtures = scope(source, repo_a, repo_b, issue_a, issue_b)
    verified = validate_fixtures(client, fixtures)
    created = []
    try:
        exercise(client, verified, run_id, created)
    finally:
        failed = []
        for node in reversed(created):
            try:
                delete_project(client, node)
                owner = verified[0][0].split("/")[0]
                result = list_owner_projects(client, owner, owner_type=resolve_owner_type(client, owner))
                if any(project.get("id") == node for project in result):
                    raise RuntimeError("Project still exists")
            except Exception:
                failed.append(node)
        if failed:
            # Print only exact IDs created in this invocation for authorized manual recovery.
            raise RuntimeError("QA Project cleanup needs manual review of returned IDs: " + ", ".join(failed))
    print("aggregate_live_cleanup=passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", required=True)
    parser.add_argument("--repo-a", required=True)
    parser.add_argument("--repo-b", required=True)
    parser.add_argument("--issue-a", required=True, type=int)
    parser.add_argument("--issue-b", required=True, type=int)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    if os.environ.get("GITHUB_REPOSITORY") and canonical_repo(args.source_repo) != canonical_repo(os.environ["GITHUB_REPOSITORY"]):
        raise SystemExit("Live aggregate source repository mismatch")
    if os.environ.get("QA_AGGREGATE_AUTHORIZED") != "true":
        raise SystemExit("Live aggregate sandbox requires QA_AGGREGATE_AUTHORIZED=true")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", args.run_id):
        raise SystemExit("Invalid QA run ID")
    token = os.environ.get("PROJECT_SETUP_PAT", "").strip()
    if not token:
        raise SystemExit("Configure the protected QA sandbox PAT")
    # Use only the secret declared by the protected workflow, never fall back to local auth.
    try:
        run(GitHubClient(token), args.source_repo, args.repo_a, args.repo_b,
            args.issue_a, args.issue_b, args.run_id + "-" + uuid.uuid4().hex[:10])
    except (ValueError, RuntimeError, OSError) as exc:
        # Raw GitHub error responses must not be printed. Keep only the cleanup IDs if necessary.
        if str(exc).startswith("QA Project cleanup needs manual review of returned IDs: "):
            raise SystemExit(str(exc)) from None
        raise SystemExit("Aggregate live gate failed. Review the authorized sandbox and API state.") from None


if __name__ == "__main__":
    main()
