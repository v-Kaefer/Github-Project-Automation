from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any

from .manifest import read_object
from .github import API_BASE, GitHubClient, split_repo


SUPPORTED_RULE_TYPES = {
    "pull_request", "required_status_checks", "non_fast_forward", "deletion",
    "required_linear_history", "required_deployments",
}


def load_rulesets(path: str) -> list[dict[str, Any]]:
    data = read_object(path)
    rulesets = data.get("rulesets") if isinstance(data, dict) else None
    if not isinstance(rulesets, list):
        raise ValueError("rulesets manifest must contain a rulesets list")
    names: set[str] = set()
    for item in rulesets:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ValueError("each ruleset needs a non-empty name")
        if item["name"] in names:
            raise ValueError(f"duplicate ruleset name: {item['name']}")
        names.add(item["name"])
        if item.get("target", "branch") != "branch":
            raise ValueError("this GPA release supports branch rulesets only")
        if not isinstance(item.get("rules"), list) or not item["rules"]:
            raise ValueError("rulesets must explicitly declare non-empty rules")
        for rule in item["rules"]:
            if not isinstance(rule, dict):
                raise ValueError("rules must be objects")
            if rule.get("type") not in SUPPORTED_RULE_TYPES:
                raise ValueError(f"unsupported ruleset rule: {rule.get('type')}")
    return rulesets


def _actor(client: GitHubClient, owner: str, actor: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(actor, dict):
        raise ValueError("bypass actor must be an object")
    actor_type = actor.get("type")
    mode = actor.get("mode", "pull_request")
    if actor_type == "team":
        slug = actor.get("slug")
        if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            raise ValueError("team bypass actor requires slug")
        item = client.request_json("GET", f"{API_BASE}/orgs/{owner}/teams/{slug}")
        return {"actor_id": item["id"], "actor_type": "Team", "bypass_mode": mode}
    if actor_type == "user":
        login = actor.get("login")
        if not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", login):
            raise ValueError("user bypass actor requires login")
        item = client.request_json("GET", f"{API_BASE}/users/{login}")
        return {"actor_id": item["id"], "actor_type": "User", "bypass_mode": mode}
    if actor_type == "organization_admin":
        return {"actor_id": None, "actor_type": "OrganizationAdmin", "bypass_mode": mode}
    if actor_type == "repository_role":
        role_id = actor.get("id")
        if type(role_id) is not int or role_id < 1:
            raise ValueError("repository_role bypass actor requires id")
        return {"actor_id": role_id, "actor_type": "RepositoryRole", "bypass_mode": mode}
    raise ValueError(f"unsupported bypass actor type: {actor_type}")


def desired_ruleset(client: GitHubClient, repo: str, definition: dict[str, Any]) -> dict[str, Any]:
    owner, _ = split_repo(repo)
    return {
        "name": definition["name"],
        "target": "branch",
        "enforcement": definition.get("enforcement", "active"),
        "conditions": {"ref_name": definition.get("refName", {"include": ["~DEFAULT_BRANCH"]})},
        "rules": definition.get("rules", []),
        "bypass_actors": [_actor(client, owner, item) for item in definition.get("bypassActors", [])],
    }


def _comparison(value: dict[str, Any]) -> dict[str, Any]:
    """Ignore collection order and API-added empty excludes, while retaining all rules and parameters."""
    result = {key: value.get(key) for key in ("name", "target", "enforcement", "conditions", "rules", "bypass_actors")}
    # Merge-method order has no policy meaning. Retain the actual list (including
    # invalid/unknown values) in the fingerprint; only order is normalized.
    result["rules"] = deepcopy(result["rules"])
    for rule in result["rules"]:
        if not isinstance(rule, dict):
            continue
        params = rule.get("parameters")
        methods = params.get("allowed_merge_methods") if isinstance(params, dict) else None
        if rule.get("type") == "pull_request" and isinstance(methods, list) and all(isinstance(m, str) for m in methods):
            params["allowed_merge_methods"] = sorted(methods)
    for key in ("rules", "bypass_actors"):
        result[key] = sorted(result[key], key=lambda item: json.dumps(item, sort_keys=True))
    conditions = dict(result["conditions"])
    if isinstance(conditions.get("ref_name"), dict):
        refs = dict(conditions["ref_name"])
        refs.setdefault("exclude", [])
        for key in ("include", "exclude"):
            if isinstance(refs.get(key), list):
                refs[key] = sorted(refs[key])
        conditions["ref_name"] = refs
    result["conditions"] = conditions
    return result


def _equivalent(full: dict[str, Any], desired: dict[str, Any]) -> bool:
    observed = _comparison(full)
    expected = _comparison(desired)
    # The GitHub REST schema lists precisely these three merge methods but
    # does not declare a default. In GPA, an omitted method restriction is
    # satisfied by the actual unrestricted set, not by a restricted subset.
    # Never discard unknown server parameters or an explicitly desired value.
    # https://docs.github.com/en/rest/repos/rules
    unrestricted = ["merge", "rebase", "squash"]
    expected_pull = [rule for rule in expected["rules"] if rule.get("type") == "pull_request"]
    observed_pull = [rule for rule in observed["rules"] if rule.get("type") == "pull_request"]
    if len(expected_pull) == len(observed_pull) == 1:
        requested = expected_pull[0].get("parameters")
        live = observed_pull[0].get("parameters")
        if (isinstance(requested, dict) and "allowed_merge_methods" not in requested
                and isinstance(live, dict) and live.get("allowed_merge_methods") == unrestricted):
            del live["allowed_merge_methods"]
            observed["rules"] = sorted(observed["rules"], key=lambda rule: json.dumps(rule, sort_keys=True))
    return observed == expected


def plan_rulesets(client: GitHubClient, repo: str, path: str) -> tuple[str, list[tuple[str, dict[str, Any], int | None]]]:
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo) or repo.split("/")[-1] in {".", ".."}:
        raise ValueError("Invalid ruleset repository")
    desired = [desired_ruleset(client, repo, item) for item in load_rulesets(path)]
    current = client.paginated(f"{API_BASE}/repos/{repo}/rulesets?includes_parents=false")
    by_name = {}
    observed = {}
    wanted = {item["name"] for item in desired}
    for entry in current:
        if not isinstance(entry, dict) or not entry.get("name") or type(entry.get("id")) is not int:
            raise ValueError("Incomplete ruleset listing")
        name = entry["name"]
        if name not in wanted:
            continue
        if name in by_name or entry.get("source_type") != "Repository" or ("target" in entry and entry["target"] != "branch"):
            raise ValueError(f"Ambiguous or non-repository branch ruleset: {name}")
        by_name[name] = entry
    actions: list[tuple[str, dict[str, Any], int | None]] = []
    for item in desired:
        existing = by_name.get(item["name"])
        if not existing:
            actions.append(("create", item, None))
            continue
        full = client.request_json("GET", f"{API_BASE}/repos/{repo}/rulesets/{existing['id']}")
        if (
            not isinstance(full, dict)
            or full.get("id") != existing["id"]
            or full.get("name") != item["name"]
            or full.get("source_type") != "Repository"
            or str(full.get("source")).lower() != repo.lower()
            or full.get("target") != "branch"
            or not isinstance(full.get("rules"), list)
            or not isinstance(full.get("conditions"), dict)
            or not isinstance(full.get("bypass_actors"), list)
            or not full.get("enforcement")
        ):
            raise ValueError(f"Incomplete or mismatched ruleset details for {item['name']}")
        observed[item["name"]] = _comparison(full)
        actions.append(("unchanged" if _equivalent(full, item) else "update", item, int(existing["id"])))
    fingerprint = {
        "repo": repo,
        "observed": observed,
        "actions": [
            {"action": action, "id": identifier, "ruleset": _comparison(item)}
            for action, item, identifier in actions
        ],
    }
    plan_id = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:12]
    print(f"repository={repo}")
    for action, item, identifier in actions:
        if action != "unchanged":
            print(json.dumps({"before": observed.get(item["name"]), "after": _comparison(item)}, sort_keys=True))
        print(f"{action}: {item['name']}" + (f" (id={identifier})" if identifier else ""))
    print(f"plan-id={plan_id}")
    return plan_id, actions


def apply_rulesets(client: GitHubClient, repo: str, path: str, confirmation: str) -> None:
    plan_id, actions = plan_rulesets(client, repo, path)
    if confirmation != plan_id:
        raise ValueError(f"ruleset changes require --confirm {plan_id}")
    for action, item, identifier in actions:
        if action == "create":
            client.request_json("POST", f"{API_BASE}/repos/{repo}/rulesets", item)
        elif action == "update":
            client.request_json("PUT", f"{API_BASE}/repos/{repo}/rulesets/{identifier}", item)
    print("Ruleset reconciliation completed. No undeclared rulesets were deleted.")
