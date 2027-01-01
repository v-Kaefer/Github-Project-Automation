"""Opt-in lifecycle v1. Events identify PRs, GitHub supplies their state."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .cross_repo import canonical_repo, references, visible_text
from .github import API_BASE, GitHubClient

LOCAL = re.compile(r"\b(?:closes|fixes|resolves)\s*:?\s*#([1-9][0-9]*)\b", re.I)
CLOSING = re.compile(r"\b(?:closes|fixes|resolves)\s*:?\s*(?=[^\s]*#\d|https?://)", re.I)


def local_task(body: str, repo: str | None = None) -> int | None:
    if repo:
        refs = references(body, repo)
        if not refs and not CLOSING.search(visible_text(body)):
            return None
        if len(refs) != 1 or refs[0][0] != repo.lower():
            raise ValueError("Unverified or conflicting task reference")
        return refs[0][1]
    body = visible_text(body)
    matches = list(LOCAL.finditer(body))
    numbers = {int(m[1]) for m in matches}
    if len(numbers) > 1 or len(matches) != len(CLOSING.findall(body)):
        raise ValueError("Expected a single unqualified local task reference")
    if any(re.match(r"\s*(?:,|and)\s*(?:\S+)?#\d", body[m.end():], re.I) for m in matches):
        raise ValueError("Ambiguous closing references")
    return next(iter(numbers), None)


@dataclass(frozen=True)
class LiveEvent:
    pull: dict

    def payload(self):
        return {"pull_request": self.pull, "action": "closed" if self.pull["state"] == "closed" else "synchronize"}


def phase(pr: dict) -> str:
    if pr.get("state") == "open" and type(pr.get("draft")) is bool:
        return "draft" if pr["draft"] else "review"
    if pr.get("state") == "closed":
        if type(pr.get("merged")) is bool:
            return "merged" if pr["merged"] else "closed"
        if "merged_at" in pr:
            if pr["merged_at"] is None:
                return "closed"
            if isinstance(pr["merged_at"], str) and pr["merged_at"]:
                return "merged"
    raise ValueError("Incomplete live PR lifecycle data")


def _local(pr, repo):
    return all(((pr.get(side) or {}).get("repo") or {}).get("full_name", "").lower() == repo.lower()
               for side in ("head", "base"))


def live_event(client: GitHubClient, repo: str, event: dict | LiveEvent, *,
               allow_foreign_head: bool = False) -> LiveEvent:
    if isinstance(event, LiveEvent):
        return event
    prs = [event["pull_request"]] if event.get("pull_request") else (event.get("workflow_run") or {}).get("pull_requests")
    if not isinstance(prs, list) or len(prs) != 1:
        raise ValueError("Expected exactly one event PR")
    number = prs[0].get("number")
    if type(number) is not int or number < 1:
        raise ValueError("Invalid PR number")
    pr = client.request_json("GET", f"{API_BASE}/repos/{repo}/pulls/{number}")
    if (not isinstance(pr, dict) or pr.get("number") != number
            or "body" not in pr or not isinstance(pr["body"], (str, type(None)))):
        raise ValueError("Untrusted or incomplete live PR")
    repositories = {}
    for side in ("head", "base"):
        branch = pr.get(side)
        if (not isinstance(branch, dict) or not isinstance(branch.get("ref"), str)
                or not branch["ref"].strip() or not isinstance(branch.get("repo"), dict)):
            raise ValueError("Untrusted or incomplete live PR")
        repositories[side] = canonical_repo(branch["repo"].get("full_name"))
    local = canonical_repo(repo)
    if repositories["base"] != local or (repositories["head"] != local and not allow_foreign_head):
        raise ValueError("Untrusted or incomplete live PR")
    return LiveEvent(dict(pr, merged=phase(pr) == "merged"))


def task_phase(client: GitHubClient, repo: str, task_number: int, *, current=None, promotion_paths=()) -> str | None:
    """Highest-priority phase across all same-repository implementation PRs."""
    pulls = client.paginated(f"{API_BASE}/repos/{repo}/pulls?state=all")
    if current is not None:
        pulls = [pr for pr in pulls if pr.get("number") != current["number"]] + [current]
    phases = set()
    seen = set()
    for pr in pulls:
        if "body" not in pr:
            raise ValueError("Missing PR body")
        body = pr["body"] or ""
        refs = references(body, repo)
        if (repo.lower(), task_number) not in refs:
            visible = visible_text(body)
            if not refs and re.search(rf"(?:#|/issues/){task_number}\b", visible) and CLOSING.search(visible):
                raise ValueError("Ambiguous task reference")
            continue
        if type(pr.get("number")) is not int or pr["number"] in seen:
            raise ValueError("Missing or duplicate linked PR number")
        seen.add(pr["number"])
        if not all(((pr.get(side) or {}).get("repo") or {}).get("full_name") for side in ("head", "base")):
            # A deleted fork cannot be trusted to drive a task transition.
            raise ValueError("Unverifiable linked PR head")
        if not _local(pr, repo):
            continue
        if not pr["head"].get("ref") or not pr["base"].get("ref"):
            raise ValueError("Missing linked PR branch")
        if any(pr["head"]["ref"] == path["head"] and pr["base"]["ref"] == path["base"]
               for path in promotion_paths):
            continue
        if local_task(body, repo) == task_number:
            phases.add(phase(pr))
    return next((key for key in ("review", "draft", "merged", "closed") if key in phases), None)


def vacant_labels(names, existing, prefixes):
    """Only seed unambiguous families for which no value has already been chosen."""
    result = set()
    for prefix in prefixes:
        candidates = {s for s in names if s.startswith(prefix)}
        if len(candidates) == 1 and not any(s.casefold().startswith(prefix.casefold()) for s in existing):
            result.update(candidates)
    return sorted(result)
