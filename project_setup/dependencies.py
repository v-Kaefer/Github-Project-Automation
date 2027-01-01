"""Project GitHub-native issue dependencies onto the GPA blocked status and body.

Native relationships, not guesses from issue prose, determine prerequisites.
Only open issues in the selected repository can be updated.
"""
from __future__ import annotations

import argparse
import json
import re
import urllib.parse

from .aggregate import fingerprint
from .cross_repo import canonical_repo
from .github import API_BASE, mutate_with_readback, require_client

BLOCKED = "status:blocked"
MANUAL = "gpa:manual"
STATUSES = {"status:backlog", "status:ready", "status:in-progress", "status:in-review", "status:done"}
START = "<!-- gpa:dependencies:start "
END = "<!-- gpa:dependencies:end -->"
MARKER = re.compile(r"(?m)^<!-- gpa:dependencies:start (\{[^\r\n]*\}) -->\r?\n.*?^<!-- gpa:dependencies:end -->", re.S)


def render_block(dependencies, owned, prior):
    metadata = json.dumps({"owned": owned, "prior": prior}, sort_keys=True, separators=(",", ":"))
    lines = [START + metadata + " -->", "## GPA Dependencies"]
    for dep in dependencies:
        status = "completed" if dep["completed"] else "pending"
        lines.append(f"- {dep['reference']} — {status}")
    if not dependencies:
        lines.append("- No native prerequisites registered.")
    lines.append(END)
    return "\n".join(lines)


def managed_block(body):
    matches = list(MARKER.finditer(body))
    if not matches and START not in body and END not in body:
        return None, None
    if len(matches) != 1 or body.count(START) != 1 or body.count(END) != 1:
        raise ValueError("Ambiguous or malformed GPA dependency block")
    match = matches[0]
    try:
        metadata = json.loads(match[1])
    except json.JSONDecodeError as exc:
        raise ValueError("Malformed GPA dependency metadata") from exc
    if (not isinstance(metadata, dict) or set(metadata) != {"owned", "prior"}
            or type(metadata["owned"]) is not bool
            or (metadata["prior"] is not None and (not isinstance(metadata["prior"], str) or metadata["prior"].casefold() not in STATUSES))
            or (not metadata["owned"] and metadata["prior"] is not None)):
        raise ValueError("Invalid GPA dependency ownership metadata")
    return match, metadata


def _body_with_block(body, match, block):
    if match:
        if block is None:
            # Preserve all human text, including any unrelated whitespace. Only
            # remove the separator introduced when appending the managed block.
            start = match.start()
            if start >= 2 and body[start - 2:start] == "\n\n":
                start -= 2
            return body[:start] + body[match.end():]
        return body[:match.start()] + block + body[match.end():]
    if block is None:
        return body
    return body + ("\n\n" if body else "") + block


def _repo_from_issue(row):
    url = row.get("repository_url")
    prefix = API_BASE + "/repos/"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError("Unverified issue repository")
    return canonical_repo(url[len(prefix):])


def _identity(row, expected_repo=None, expected_number=None):
    if not isinstance(row, dict) or "pull_request" in row or type(row.get("number")) is not int or row["number"] < 1:
        raise ValueError("Dependency must be an issue")
    if type(row.get("id")) is not int or row["id"] < 1 or not isinstance(row.get("node_id"), str) or not row["node_id"]:
        raise ValueError("Incomplete issue identity")
    repo = _repo_from_issue(row)
    if (expected_repo is not None and repo != expected_repo) or (expected_number is not None and row["number"] != expected_number):
        raise ValueError("Mismatched issue identity")
    return repo, row["number"], row["id"], row["node_id"]


def _state(row):
    if row.get("state") not in ("open", "closed") or "state_reason" not in row:
        raise ValueError("Incomplete dependency state")
    if row["state"] == "open":
        if row["state_reason"] not in (None, "reopened"):
            raise ValueError("Unexpected open issue state reason")
    elif row["state_reason"] not in (None, "completed", "not_planned", "duplicate"):
        raise ValueError("Unknown dependency completion reason")
    return row["state"] == "closed" and row["state_reason"] == "completed"


def _labels(issue):
    rows = issue.get("labels")
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("name"), str)
                                         or not row["name"] for row in rows):
        raise ValueError("Incomplete issue labels")
    names = [row["name"] for row in rows]
    if len({n.casefold() for n in names}) != len(names):
        raise ValueError("Ambiguous issue labels")
    return sorted(names, key=str.casefold)


def _read(client, repo, number):
    row = client.get_issue(repo, number)
    _identity(row, repo, number)
    _state(row)
    if "body" not in row or not isinstance(row["body"], (str, type(None))) or not row.get("updated_at"):
        raise ValueError("Incomplete issue body or revision")
    _labels(row)
    return row


def _related(client, repo, number, row, relation):
    endpoint = f"{API_BASE}/repos/{repo}/issues/{number}/dependencies/{relation}"
    items = client.paginated(endpoint)
    if not isinstance(items, list):
        raise ValueError("Incomplete dependency list")
    summary = row.get("issue_dependencies_summary")
    if summary is not None:
        if not isinstance(summary, dict):
            raise ValueError("Invalid dependency summary")
        total = summary.get("total_" + relation)
        if type(total) is not int or total != len(items):
            raise ValueError("Dependency listing is incomplete or changed")
    seen = set()
    result = []
    for item in items:
        identity = _identity(item)
        if identity[2] in seen or identity[2] == row["id"]:
            raise ValueError("Duplicate or self dependency")
        seen.add(identity[2])
        result.append((identity, item))
    return result


def _dependencies(client, repo, number, issue):
    deps = []
    for (source_repo, source_number, source_id, source_node), hint in _related(client, repo, number, issue, "blocked_by"):
        live = _read(client, source_repo, source_number)
        if _identity(live) != (source_repo, source_number, source_id, source_node):
            raise ValueError("Dependency identity changed")
        completed = _state(live)
        if _state(hint) != completed:
            raise ValueError("Dependency state changed during read")
        deps.append({"reference": f"#{source_number}" if source_repo == repo else f"{source_repo}#{source_number}",
                     "repo": source_repo, "number": source_number, "id": source_id,
                     "state": live["state"], "state_reason": live["state_reason"], "completed": completed})
    return sorted(deps, key=lambda dep: (dep["repo"], dep["number"]))


def _plan_issue(client, repo, number):
    issue = _read(client, repo, number)
    body, labels = issue["body"] or "", _labels(issue)
    original = {"id": issue["id"], "node": issue["node_id"], "updated_at": issue["updated_at"],
                "body": body, "labels": labels, "state": issue["state"], "reason": issue["state_reason"]}
    report = {"issue": number, "status": "unchanged", "blockers": [], "dependencies": [],
              "labels_before": labels, "labels_after": labels, "body_changed": False}
    if issue["state"] != "open" or MANUAL in {name.casefold() for name in labels}:
        return {"snapshot": original, "body": body, "report": dict(report, status="skipped")}
    deps = _dependencies(client, repo, number, issue)
    report.update(dependencies=deps, blockers=[d["reference"] for d in deps if not d["completed"]])
    match, metadata = managed_block(body)
    status = [name for name in labels if name.casefold().startswith("status:")]
    if len(status) > 1 or any(name.casefold() not in STATUSES | {BLOCKED} for name in status):
        return {"snapshot": original, "body": body, "report": dict(report, status="conflict", reason="ambiguous status labels")}
    current = status[0] if status else None
    blocked_now = bool(report["blockers"])
    is_blocked = current is not None and current.casefold() == BLOCKED
    # A pre-existing manual blocked label is never owned by GPA. If a human
    # replaces an owned label, a still-pending native dependency may block it
    # again using the new status as the return point. Use gpa:manual to opt out.
    owned = bool(metadata and metadata["owned"] and is_blocked)
    prior = metadata["prior"] if owned else None
    desired = list(labels)
    if blocked_now and not is_blocked:
        if current is not None:
            desired.remove(current)
        desired.append(BLOCKED)
        owned, prior = True, current
    elif not blocked_now and owned:
        desired.remove(current)
        if prior:
            desired.append(prior)
        owned, prior = False, None
    if not blocked_now and not owned:
        prior = None
    desired = sorted(desired, key=str.casefold)
    block = render_block(deps, owned, prior) if deps else None
    new_body = _body_with_block(body, match, block)
    changed = new_body != body or desired != labels
    report.update(status="planned" if changed else "unchanged", labels_after=desired, body_changed=new_body != body)
    return {"snapshot": original, "body": new_body, "report": report}


def _numbers(client, repo, issue, all_issues, include_dependents):
    if all_issues:
        rows = client.paginated(f"{API_BASE}/repos/{repo}/issues?state=open")
        numbers = set()
        seen = set()
        for row in rows:
            if "pull_request" in row:
                continue
            identity = _identity(row, repo)
            if identity[1] in seen or row.get("state") != "open":
                raise ValueError("Invalid open-issue listing")
            seen.add(identity[1])
            summary = row.get("issue_dependencies_summary")
            # Explicit total zero + no marker is enough to skip; otherwise read.
            if isinstance(summary, dict) and type(summary.get("total_blocked_by")) is int and summary["total_blocked_by"] == 0:
                body = row.get("body")
                if isinstance(body, (str, type(None))) and "body" in row and START not in (body or "") and END not in (body or ""):
                    continue
            numbers.add(identity[1])
        return sorted(numbers)
    if type(issue) is not int or issue < 1:
        raise ValueError("Supply a positive issue number")
    numbers = {issue}
    if include_dependents:
        row = _read(client, repo, issue)
        for (target_repo, target_number, _, _), _ in _related(client, repo, issue, row, "blocking"):
            # Never mutate a foreign repository. Its own workflow/manual sync
            # handles cross-repo notifications.
            if target_repo == repo:
                numbers.add(target_number)
    return sorted(numbers)


def reconcile(client, repo, *, issue=None, all_issues=False, include_dependents=False, confirm=None, max_changes=100):
    repo = canonical_repo(repo)
    if type(max_changes) is not int or max_changes < 1:
        raise ValueError("max_changes must be positive")
    if all_issues == (issue is not None) or (all_issues and include_dependents):
        raise ValueError("Select --all or --issue; dependents requires --issue")
    numbers = _numbers(client, repo, issue, all_issues, include_dependents)
    plans = [_plan_issue(client, repo, number) for number in numbers]
    reports = [plan["report"] for plan in plans]
    result = {"repo": repo, "issues": reports, "plan_id": fingerprint([repo, plans]),
              "changes": sum(row["status"] == "planned" for row in reports),
              "conflicts": sum(row["status"] == "conflict" for row in reports), "writes": 0,
              "dry_run": confirm is None}
    if confirm is None:
        return result
    if confirm != result["plan_id"] or result["conflicts"] or result["changes"] > max_changes:
        raise ValueError("Review a fresh dependency plan; conflicting or excessive changes are not authorized")
    if any(p["report"]["status"] == "planned" and BLOCKED in p["report"]["labels_after"]
           and BLOCKED not in p["report"]["labels_before"] for p in plans):
        label = client.request_json("GET", f"{API_BASE}/repos/{repo}/labels/" + urllib.parse.quote(BLOCKED, safe=""))
        if not isinstance(label, dict) or label.get("name") != BLOCKED:
            raise ValueError("Create canonical status:blocked using the reviewed GPA labels manifest first")
    for plan in plans:
        report = plan["report"]
        if report["status"] != "planned":
            continue
        number = report["issue"]
        if _plan_issue(client, repo, number) != plan:
            raise RuntimeError("Issue or dependencies changed during apply; review a fresh plan")
        payload = {}
        if report["body_changed"]:
            payload["body"] = plan["body"]
        if report["labels_after"] != report["labels_before"]:
            payload["labels"] = report["labels_after"]

        def verify():
            live = _read(client, repo, number)
            return True if (live["id"] == plan["snapshot"]["id"] and (live["body"] or "") == plan["body"]
                            and _labels(live) == report["labels_after"]) else None

        mutate_with_readback(lambda: client.update_issue(repo, number, payload), verify)
        if verify() is None:
            raise RuntimeError("Dependency update not confirmed; inspect current issue before retrying")
        result["writes"] += 1
    return result


def _command(args):
    if args.live != bool(args.confirm):
        raise ValueError("Use --live and --confirm together")
    repo = canonical_repo(args.repo)
    result = reconcile(require_client(repo), repo, issue=args.issue, all_issues=args.all,
                       include_dependents=args.include_dependents, confirm=args.confirm,
                       max_changes=args.max_changes)
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["conflicts"]))


def register_dependencies(subcommands):
    parser = subcommands.add_parser("dependencies", help="Reconcile native issue dependency status and description")
    commands = parser.add_subparsers(dest="dependency_command", required=True)
    sync = commands.add_parser("sync")
    sync.add_argument("--repo", required=True)
    scope = sync.add_mutually_exclusive_group(required=True)
    scope.add_argument("--issue", type=int)
    scope.add_argument("--all", action="store_true")
    sync.add_argument("--include-dependents", action="store_true")
    sync.add_argument("--max-changes", type=int, default=100)
    mode = sync.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    sync.add_argument("--confirm")
    sync.set_defaults(func=_command)
