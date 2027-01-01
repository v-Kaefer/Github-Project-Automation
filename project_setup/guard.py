"""One reviewed issue or PR per invocation. No event payload authorizes a write."""
from __future__ import annotations

import hashlib
import json
import re

from .cross_repo import canonical_repo, references
from .github import API_BASE, mutate_with_readback, require_client
from .lifecycle import phase, task_phase
from .pr_sync import DEFAULT_SYNC_CONFIG, load_sync_config

LINKS = """query Development($id:ID!) {
  node(id:$id) { ... on PullRequest {
    id closingIssuesReferences(first:100, excludeUserLinked:false) {
      totalCount pageInfo { hasNextPage }
      nodes { id }
    }
  } }
}"""
REASONS = {"close": ("closed", "completed"), "reopen": ("open", "reopened")}


def _issue(client, repo, number):
    issue = client.get_issue(repo, number)
    if ("pull_request" in issue or issue.get("number") != number or not issue.get("node_id")
            or issue.get("repository_url", "").lower() != f"{API_BASE}/repos/{repo}"
            or issue.get("state") not in ("open", "closed") or "state_reason" not in issue
            or not issue.get("updated_at") or not isinstance(issue.get("labels"), list)
            or not all(isinstance(label, dict) and label.get("name") for label in issue["labels"])):
        raise ValueError("Missing or mismatched issue data")
    return issue


def _pull(client, repo, number):
    pull = client.request_json("GET", f"{API_BASE}/repos/{repo}/pulls/{number}")
    if (pull.get("number") != number or not pull.get("node_id") or not pull.get("updated_at")
            or "body" not in pull or not isinstance(pull["body"], (str, type(None)))
            or any(not (pull.get(side) or {}).get("ref") for side in ("head", "base"))):
        raise ValueError("Missing or mismatched PR data")
    return pull


def _linked(client, pull):
    result = client.graphql(LINKS, {"id": pull["node_id"]}).get("node") or {}
    data = result.get("closingIssuesReferences") or {}
    nodes = data.get("nodes")
    if (result.get("id") != pull["node_id"] or not isinstance(nodes, list)
            or type(data.get("totalCount")) is not int or data["totalCount"] != len(nodes)
            or (data.get("pageInfo") or {}).get("hasNextPage") is not False
            or not all(isinstance(node, dict) and node.get("id") for node in nodes)):
        raise ValueError("Incomplete native Development links")
    ids = {node["id"] for node in nodes}
    if len(ids) != len(nodes):
        raise ValueError("Duplicate native Development links")
    return ids


def _decision(client, repo, issue, pull, policy, append, promotions):
    labels = {label["name"].lower() for label in issue["labels"]}
    state, reason = issue["state"], issue["state_reason"]
    if policy == "report" or "gpa:manual" in labels:
        return "skip", "report only or manual override"
    if policy == "non-code":
        if {"gpa:non-code", "gpa:done"} <= labels and state == "open" and reason is None:
            return "close", "non-code completion explicitly marked"
        return "skip", "non-code completion not authorized"
    if "gpa:non-code" in labels:
        return "skip", "non-code issue"
    if any(((pull[side].get("repo") or {}).get("full_name") or "").lower() != repo for side in ("head", "base")):
        return "skip", "foreign or unverifiable repository"
    if any(pull["head"]["ref"] == path["head"] and pull["base"]["ref"] == path["base"] for path in promotions):
        return "skip", "promotion PR"
    body = pull["body"] or ""
    refs = references(body, repo)
    number = issue["number"]
    if policy == "backfill":
        links = _linked(client, pull)
        if issue["node_id"] in links:
            return "skip", "native link already present"
        if links or refs or re.search(r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s*:?\s*(?:#|\S+[#/])", body, re.I):
            return "skip", "existing or ambiguous references"
        if state != "open" or phase(pull) not in ("review", "draft"):
            return "skip", "requires an open issue and PR"
        repository = client.request_json("GET", f"{API_BASE}/repos/{repo}")
        if (repository.get("full_name", "").lower() != repo
                or repository.get("default_branch") != pull["base"]["ref"]):
            return "skip", "requires a verified default branch"
        if not append or references(_append(body, number), repo) != [(repo, number)]:
            return "skip", "body append unsupported or not authorized"
        return "append", f"Closes #{number}"
    if refs != [(repo, number)]:
        return "skip", "missing or ambiguous task"
    current = phase(pull)
    result = task_phase(client, repo, number, current=pull,
                        promotion_paths=promotions)
    if result == current == "merged" and state == "open" and reason is None:
        return "close", "implementation merged"
    if result == current and current in ("review", "draft") and state == "closed" and reason == "completed":
        return "reopen", "implementation still open"
    return "skip", "preserved reason or no verified transition"


def _append(body, number):
    return (body + "\n\n" if body else "") + f"Closes #{number}"


def guard(client, repo, number, *, policy="report", pr=None, allow_body_append=False, confirm=None,
          promotion_paths=None):
    repo = canonical_repo(repo)
    if policy not in ("report", "code", "non-code", "backfill") or type(number) is not int or number < 1:
        raise ValueError("Invalid guard policy or issue number")
    needs_pr = policy in ("code", "backfill")
    if needs_pr and (type(pr) is not int or pr < 1 or pr == number):
        raise ValueError("Code and backfill policies require a distinct positive --pr")
    issue = _issue(client, repo, number)
    pull = _pull(client, repo, pr) if needs_pr else None
    promotions = DEFAULT_SYNC_CONFIG["promotionPaths"] if promotion_paths is None else promotion_paths
    action, why = _decision(client, repo, issue, pull, policy, allow_body_append, promotions)
    report = {"repo": repo, "issue": number, "pr": pr, "policy": policy, "action": action,
              "reason": why, "state": issue["state"], "state_reason": issue["state_reason"]}
    snapshot = json.dumps([report, issue, pull, allow_body_append, promotions], sort_keys=True, allow_nan=False)
    report.update(plan_id=hashlib.sha256(snapshot.encode()).hexdigest(), dry_run=confirm is None, writes=0)
    if confirm is None:
        return report
    if confirm != report["plan_id"]:
        raise ValueError("Stale guard confirmation")
    if action == "skip":
        return report
    # Check human edits once more after the potentially long PR scan.
    if _issue(client, repo, number) != issue or (pull and _pull(client, repo, pr) != pull):
        raise ValueError("Issue or PR changed during guard review")
    if action == "append":
        desired = _append(pull["body"] or "", number)

        def write():
            return client.request_json("PATCH", f"{API_BASE}/repos/{repo}/pulls/{pr}", {"body": desired})

        def verify():
            row = _pull(client, repo, pr)
            if (row["node_id"] == pull["node_id"] and row["body"] == desired
                    and issue["node_id"] in _linked(client, row)):
                return True
            return None
    else:
        state, reason = REASONS[action]

        def write():
            return client.update_issue(repo, number, {"state": state, "state_reason": reason})

        def verify():
            row = _issue(client, repo, number)
            if row["node_id"] == issue["node_id"] and (row["state"], row["state_reason"]) == (state, reason):
                return True
            return None

    mutate_with_readback(write, verify)
    if not verify():
        raise RuntimeError("Unverified change. Inspect live issue, PR body and Development before retrying.")
    return {**report, "writes": 1}


def _run(args):
    if args.live != (args.confirm is not None) or (args.live and not args.confirm):
        raise ValueError("Supply --live and --confirm together")
    repo = canonical_repo(args.repo)
    promotions = load_sync_config(args.config)["promotionPaths"]
    report = guard(require_client(repo), repo, args.issue, policy=args.policy, pr=args.pr,
                   allow_body_append=args.allow_body_append, confirm=args.confirm, promotion_paths=promotions)
    print(json.dumps(report, sort_keys=True))
    return 0


def register_guard(subcommands):
    parser = subcommands.add_parser("guard", help="Review issue closure and Development links")
    commands = parser.add_subparsers(dest="guard_command", required=True)
    for name in ("check", "backfill"):
        command = commands.add_parser(name)
        command.add_argument("--repo", required=True)
        command.add_argument("--config", default="project_setup.json")
        command.add_argument("--issue", type=int, required=True)
        command.add_argument("--pr", type=int, required=name == "backfill")
        if name == "check":
            command.add_argument("--policy", choices=["report", "code", "non-code"], default="report")
            command.set_defaults(allow_body_append=False)
        else:
            command.set_defaults(policy="backfill")
            command.add_argument("--allow-body-append", action="store_true")
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true")
        mode.add_argument("--live", action="store_true")
        command.add_argument("--confirm")
        command.set_defaults(func=_run)
