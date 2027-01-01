from __future__ import annotations

import heapq
import json
import re
import urllib.parse

from .github import API_BASE, GitHubClient, mutate_with_readback


def load_backlog(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict) or not isinstance(data.get("phases"), list):
        raise ValueError("backlog manifest must contain a phases list")
    return data


def task_title(task: str | dict) -> str:
    if isinstance(task, str):
        return task
    title = task.get("title")
    if not title:
        raise ValueError("task objects must define title")
    return str(title)


def issue_node_id(client: GitHubClient, repo: str, number: int) -> str:
    owner, name = repo.split("/", 1)
    query = """
    query($owner:String!, $repo:String!, $number:Int!) {
      repository(owner:$owner, name:$repo) { issue(number:$number) { id } }
    }
    """
    data = client.graphql(query, {"owner": owner, "repo": name, "number": number})
    issue = data["repository"]["issue"]
    if not issue:
        raise RuntimeError(f"Issue #{number} was not found in {repo}")
    return issue["id"]


def add_sub_issue(client: GitHubClient, repo: str, parent_number: int, child_number: int) -> None:
    mutation = """
    mutation($parent:ID!, $child:ID!) {
      addSubIssue(input:{issueId:$parent, subIssueId:$child}) { clientMutationId }
    }
    """
    client.graphql(
        mutation,
        {
            "parent": issue_node_id(client, repo, parent_number),
            "child": issue_node_id(client, repo, child_number),
        },
    )


_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,79}$")
_TASK_PREFIX = re.compile(r"^(T-[0-9]+(?:\.[0-9]+)*)\b", re.ASCII | re.I)


def _array(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name} must be an array")
    return value


def _ids(value, name):
    values = _array(value, name)
    if any(not isinstance(item, str) or not _ID.fullmatch(item) for item in values):
        raise ValueError(f"{name} must contain valid stable IDs")
    if len({item.casefold() for item in values}) != len(values):
        raise ValueError(f"{name} contains duplicates")
    return values


def _stable_id(value, name):
    if value is not None and (not isinstance(value, str) or not _ID.fullmatch(value)):
        raise ValueError(f"Invalid {name}: expected a stable ID")
    return value


def _labels(value):
    labels = _array(value, "labels")
    if any(not isinstance(label, str) or not label for label in labels):
        raise ValueError("labels must contain nonempty strings")
    return labels


def _blocked_labels(labels):
    statuses = [label for label in labels if label.casefold().startswith("status:")]
    if len(statuses) > 1:
        raise ValueError("Dependent issues must have at most one status label")
    prior = statuses[0] if statuses else None
    if prior and prior.casefold() == "status:blocked":
        return labels, False, None
    from .dependencies import STATUSES
    if prior and prior.casefold() not in STATUSES:
        raise ValueError("Dependent issue status must use a canonical GPA status")
    return [label for label in labels if label != prior] + ["status:blocked"], True, prior


def _backlog_plan(data):
    """Validate the whole graph, with parent-before-child edges, prior to any write."""
    rows, identities = [], {}
    default_labels = _labels(data.get("defaultIssueLabels", []))

    def append(row):
        stable = row["identifier"]
        if stable is not None:
            if stable.casefold() in identities:
                raise ValueError(f"Duplicate backlog identifier: {stable}")
            identities[stable.casefold()] = len(rows)
        row["labels"] = list(dict.fromkeys(row["labels"]))
        if row["depends"]:
            row["labels"], row["owned"], row["prior"] = _blocked_labels(row["labels"])
        rows.append(row)
        return len(rows) - 1

    for phase in data["phases"]:
        if not isinstance(phase, dict):
            raise ValueError("phase must be an object")
        milestone = phase.get("milestone", "")
        for story in _array(phase.get("stories", []), "stories"):
            if not isinstance(story, dict) or not isinstance(story.get("title"), str) or not story["title"].strip():
                raise ValueError("story must define a nonempty title")
            story_id = _stable_id(story.get("storyId"), "storyId")
            story_body = "\n\n".join(
                [
                    story.get("body", "## Context\n- Describe the expected outcome."),
                    f"## Acceptance criteria\n{story.get('acceptanceCriteria', '- Define acceptance criteria.')}",
                    f"## Test strategy\n{story.get('testStrategy', '- Define the test strategy.')}",
                    f"## Definition of Done\n{story.get('dod', '- Define the completion criteria.')}",
                    f"- Milestone: {milestone}\n- Item type: user-story",
                ]
            )
            parent = append({"identifier": story_id, "title": story["title"], "body": story_body,
                             "labels": [*_labels(story.get("labels", [])), *default_labels],
                             "depends": _ids(story.get("dependsOn", []), "story dependsOn"),
                             "parent": None})
            for task in _array(story.get("tasks", []), "tasks"):
                if not isinstance(task, (str, dict)):
                    raise ValueError("task must be a string or object")
                title = task_title(task)
                if not title.strip():
                    raise ValueError("task must define a nonempty title")
                fields = task if isinstance(task, dict) else {}
                task_id = _stable_id(fields.get("taskId"), "taskId")
                if task_id is None and (match := _TASK_PREFIX.match(title.strip())):
                    task_id = match[1]
                append({"identifier": task_id, "title": title, "body": None,
                        "labels": ["type:task", "status:backlog"],
                        "depends": _ids(fields.get("dependsOn", []), "task dependsOn"),
                        "parent": parent})
    for position, row in enumerate(rows):
        prerequisites = []
        for ref in row["depends"]:
            target = identities.get(ref.casefold())
            if target is None:
                raise ValueError(f"Unknown prerequisite: {ref}")
            if target == position:
                raise ValueError(f"Self-dependency: {ref}")
            prerequisites.append(target)
        row["prerequisites"] = prerequisites
        if row["depends"] and row["body"] and ("<!-- gpa:dependencies:start" in row["body"]
                                              or "<!-- gpa:dependencies:end" in row["body"]):
            raise ValueError("Story body already contains reserved GPA dependency markers")
    incoming = []
    followers = [[] for _ in rows]
    for position, row in enumerate(rows):
        edges = set(row["prerequisites"])
        if row["parent"] is not None:
            edges.add(row["parent"])
        incoming.append(len(edges))
        for edge in edges:
            followers[edge].append(position)
    ready = [idx for idx, count in enumerate(incoming) if count == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        position = heapq.heappop(ready)
        order.append(position)
        for follower in followers[position]:
            incoming[follower] -= 1
            if not incoming[follower]:
                heapq.heappush(ready, follower)
    if len(order) != len(rows):
        raise ValueError("Circular backlog dependency or dependency contradicts parent-before-child")
    return rows, order


def _task_body(parent, number):
    parent_reference = parent["identifier"] or "US-XX"
    if number:
        parent_reference += f" (#{number})"
    return "\n\n".join(
        [
            f"Parent story: {parent_reference}",
            "## Technical scope\n- Define the implementation scope.",
            "## Completion criteria\n- Define objective completion criteria.",
            "## Test strategy\n- Define automated, smoke, or manual validation.",
            "## Expected evidence\n- Attach relevant evidence.",
            "## Definition of Done\n- Scope implemented and validated.",
            "- Item type: task/sub-issue",
        ]
    )


def _native_dependency(client, repo, number, prerequisite):
    url = f"{API_BASE}/repos/{repo}/issues/{number}/dependencies/blocked_by"

    def verify():
        rows = client.paginated(url)
        return True if any(issue.get("id") == prerequisite for issue in rows) else None

    if verify():
        return
    mutate_with_readback(
        lambda: client.request_json("POST", url, {"issue_id": prerequisite}),
        verify,
    )
    if not verify():
        raise RuntimeError(f"GitHub failed to verify native dependencies for issue #{number}")


def validate_backlog(path: str) -> None:
    """Validate the graph without contacting GitHub."""
    _backlog_plan(load_backlog(path))


def generate_issues(
    client: GitHubClient | None,
    repo: str,
    manifest: str,
    dry_run: bool = False,
    link_subissues: bool = False,
) -> None:
    rows, order = _backlog_plan(load_backlog(manifest))
    if not dry_run and client is None:
        raise RuntimeError("A GitHub client is required outside dry-run mode")
    if any(row["prerequisites"] for row in rows):
        from .cross_repo import canonical_repo
        repo = canonical_repo(repo)
        if not dry_run:
            label = client.request_json("GET", f"{API_BASE}/repos/{repo}/labels/" + urllib.parse.quote("status:blocked", safe=""))
            if not isinstance(label, dict) or label.get("name") != "status:blocked":
                raise ValueError("Install the canonical status:blocked label before generating dependent issues")
    created = {}
    need_database_ids = {idx for row in rows for idx in row["prerequisites"]}
    for idx in order:
        row = rows[idx]
        title = row["title"]
        parent = row["parent"]
        kind = "Story" if parent is None else "  Task"
        labels = row["labels"]
        prereqs = row["prerequisites"]
        if dry_run:
            print(f"[DRY-RUN] {kind}: {title} labels={labels}")
            if prereqs:
                print(f"[DRY-RUN]   Native blocked_by prerequisites: {', '.join(row['depends'])}")
                print(f"[DRY-RUN]   Body dependency section would list: {', '.join(row['depends'])}")
            continue
        assert client is not None
        parent_number = created[parent]["number"] if parent is not None else None
        body = row["body"] if parent is None else _task_body(rows[parent], parent_number)
        if prereqs:
            from .dependencies import render_block
            body += "\n\n" + render_block(
                [{"reference": f"#{created[prereq]['number']}", "completed": False} for prereq in prereqs],
                owned=row["owned"], prior=row["prior"],
            )
        try:
            issue = client.create_issue(repo, title, body, labels)
            number = issue["number"]
            if type(number) is not int or number < 1:
                raise ValueError("Invalid created issue number")
            if idx in need_database_ids and (type(issue.get("id")) is not int or issue["id"] < 1):
                raise ValueError("GitHub failed to return database ID for prerequisite")
            created[idx] = issue
            print(f"Created {kind.strip().lower()} #{number}: {title}")
            for prereq in prereqs:
                _native_dependency(client, repo, number, created[prereq]["id"])
                print(f"    Linked #{number} as blocked by #{created[prereq]['number']}")
            if link_subissues and parent is not None:
                add_sub_issue(client, repo, parent_number, number)
                print(f"    Linked #{number} as sub-issue of #{parent_number}")
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            raise RuntimeError("Backlog generation partially applied; created issues may remain. "
                               "Inspect GitHub before rerunning (creation is not idempotent).") from exc
