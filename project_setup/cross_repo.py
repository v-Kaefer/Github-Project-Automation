"""Explicit, directional issue -> PR metadata synchronization."""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from typing import Callable

from .github import API_BASE, GitHubClient, mutate_with_readback, require_client
from .manifest import REPOSITORY, load_manifest

_DIRECTIVE = re.compile(r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\b[*_]*\s*:?[*_]*\s*", re.I | re.ASCII)
_REF = re.compile(
    rf"(?:https://github\.com/({REPOSITORY})/issues/|(?:({REPOSITORY}))?#)"
    r"([1-9][0-9]{0,14})(?=$|[\s,;)\]>*!]|[.:](?=\s|$))", re.I | re.ASCII,
)
_LINK = re.compile(r"\[([^\[\]\n]*)\]\(<?([^\s<>)]*)>?\)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_KEYS = ("labels", "assignees")


def canonical_repo(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(REPOSITORY, value) or value.split("/")[1] in (".", ".."):
        raise ValueError("Expected a repository in owner/name format")
    return value.lower()


def _visible_lines(body: str):
    """Mask ignored Markdown conservatively, preserving line boundaries.

    Inline code spans may cross line breaks. A delimiter closes a span only
    when its complete backtick run matches the opener's length; shorter and
    longer interior runs remain hidden. An unclosed span is never evidence.
    """
    fence = ""
    span = 0
    # Do not concatenate lines on either side of hidden HTML comments.
    body = re.sub(r"<!--.*?(?:-->|\Z)", lambda m: " " + "\n" * m[0].count("\n"), body, flags=re.S)
    for line in body.splitlines():
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            yield ""
            continue
        # Block fences can interrupt a paragraph; treat them as hidden even
        # after an unmatched inline opener rather than exposing fenced text.
        if match := _FENCE.match(line):
            fence = match[1]
            span = 0
            yield ""
            continue
        if line.lstrip().startswith(">") or line.startswith(("    ", "\t")):
            yield ""
            continue
        visible = []
        position = 0
        for run in re.finditer(r"`+", line):
            if not span:
                visible.append(line[position:run.start()])
                visible.append(" ")
                span = len(run[0])
            elif len(run[0]) == span:
                span = 0
                visible.append(" ")
            position = run.end()
        if not span:
            visible.append(line[position:])
        yield "".join(visible)


def visible_text(body: str) -> str:
    return "\n".join(_visible_lines(body or ""))


def references(body: str, repo: str) -> list[tuple[str, int]]:
    """Return distinct closing references in order. Ignore incidental Related PR links."""
    local = canonical_repo(repo)
    found = {}
    for line in _visible_lines(body or ""):
        if not _DIRECTIVE.search(line):
            continue
        for link in _LINK.finditer(line):
            if _DIRECTIVE.search(link[1]):
                return []  # directives embedded in labels can disguise a different target
        for keyword in _DIRECTIVE.finditer(line):
            tail = line[keyword.end():]
            while tail:
                tail = tail.lstrip(" \t*_<>")
                link = _LINK.match(tail)
                ref = _REF.fullmatch(link[2]) if link else _REF.match(tail)
                if not ref:
                    break
                if (ref[1] or ref[2] or local).split("/")[1] in (".", ".."):
                    return []
                identity = (canonical_repo(ref[1] or ref[2] or local), int(ref[3]))
                if link and (label := _REF.fullmatch(link[1])) and (
                    (label[1] or label[2] or local).lower(), int(label[3])
                ) != identity:
                    return []  # deceptive link label
                found[identity] = None
                end = link.end() if link else ref.end()
                if re.fullmatch(r"[>*_]*\s*(?:,|;|,\s*and|and)\s*", tail[end:], re.I):
                    return []  # a continuation on the following line could change ownership
                sep = re.match(r"[>*_]*\s*(?:,\s*(?:and\s+)?|and\s+|;\s*|\s+)", tail[end:], re.I)
                if not sep:
                    break
                tail = tail[end + sep.end():]
    return list(found)


def _milestone(value: str) -> tuple[str, int]:
    if not isinstance(value, str) or not (match := re.fullmatch(rf"({REPOSITORY})#([1-9][0-9]{{0,14}})", value)):
        raise ValueError("Expected milestone owner/name#number")
    return canonical_repo(match[1]), int(match[2])


def validate_cross_repo(value: dict) -> None:
    if not isinstance(value, dict) or set(value) - {"enabled", "routes"} or type(value.get("enabled")) is not bool:
        raise ValueError("crossRepo requires boolean enabled and optional routes")
    routes = value.get("routes", [])
    if not isinstance(routes, list) or (value["enabled"] and not routes):
        raise ValueError("Enabled crossRepo requires a non-empty routes array")
    seen = set()
    for route in routes:
        if not isinstance(route, dict) or set(route) - {"source", "target", "milestones", *_KEYS}:
            raise ValueError("Invalid crossRepo route")
        source, target = canonical_repo(route.get("source")), canonical_repo(route.get("target"))
        if source == target or (source, target) in seen:
            raise ValueError("Duplicate or local crossRepo route")
        seen.add((source, target))
        for key in _KEYS:
            names = route.get(key, [])
            if (not isinstance(names, list) or any(not isinstance(n, str) or not n.strip() for n in names)
                    or len({n.casefold() for n in names}) != len(names)):
                raise ValueError(f"Invalid crossRepo {key} allowlist")
        mappings = route.get("milestones", {})
        if not isinstance(mappings, dict):
            raise ValueError("Invalid crossRepo milestones")
        mapped = set()
        for left, right in mappings.items():
            owner, number = _milestone(left)
            if owner != source or _milestone(right)[0] != target or number in mapped:
                raise ValueError("Mismatched or duplicate crossRepo milestone mapping")
            mapped.add(number)


def _names(record: dict, key: str) -> set[str]:
    attribute = "name" if key == "labels" else "login"
    entries = record.get(key)
    if not isinstance(entries, list) or any(
        not isinstance(item, dict) or not isinstance(item.get(attribute), str) or not item[attribute].strip()
        for item in entries
    ):
        raise RuntimeError(f"Incomplete {key} response")
    return {item[attribute].casefold() for item in entries}


def _metadata(record: dict, repo: str, number: int) -> dict:
    if (record.get("number") != number or not record.get("node_id")
            or str(record.get("repository_url", "")).lower() != f"{API_BASE}/repos/{repo}"
            or "milestone" not in record):
        raise RuntimeError("Incomplete or redirected issue response")
    milestone = record["milestone"]
    if milestone is not None:
        if not isinstance(milestone, dict) or type(milestone.get("number")) is not int or milestone["number"] < 1:
            raise RuntimeError("Invalid issue milestone")
        milestone = milestone["number"]
    return {"node": record["node_id"], "milestone": milestone, **{k: sorted(_names(record, k)) for k in _KEYS}}


def _skip(reason: str) -> dict:
    return {"status": "skipped", "reason": reason, "changes": {}, "planId": None}


def _digest(state: dict) -> str:
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:24]


def plan_cross_repo(client: GitHubClient, config: dict, repo: str, pr_number: int, *,
                    source_client: Callable[[str], GitHubClient] | None = None) -> dict:
    """GET-only plan for the guard and CLI. Resolve the source client after authorization."""
    target = canonical_repo(repo)
    if type(pr_number) is not int or pr_number < 1:
        raise ValueError("Invalid PR number")
    policy = config.get("prAutomation", {}).get("crossRepo", {"enabled": False})
    validate_cross_repo(policy)
    if not policy["enabled"]:
        return _skip("disabled")
    if type(config.get("schemaVersion")) is not int or config["schemaVersion"] != 1:
        raise ValueError("crossRepo requires schemaVersion 1")
    routes = {canonical_repo(r["source"]): r for r in policy["routes"] if canonical_repo(r["target"]) == target}
    if not routes:
        return _skip("target not allowed")
    base = f"{API_BASE}/repos/{target}"
    pr = client.request_json("GET", f"{base}/pulls/{pr_number}")
    if pr.get("number") != pr_number or pr.get("state") != "open" or not pr.get("node_id"):
        return _skip("missing or closed PR")
    for side in ("base", "head"):
        slug = ((pr.get(side) or {}).get("repo") or {}).get("full_name")
        if not slug or canonical_repo(slug) != target:
            return _skip("fork or missing repository")
    if not pr["head"].get("sha"):
        return _skip("missing PR revision")
    refs = references(pr.get("body"), target)
    if len(refs) != 1:
        return _skip("missing or ambiguous task")
    source, number = refs[0]
    if source not in routes:
        return _skip("source not allowed")
    route = routes[source]
    reader = source_client(source) if source_client else client
    issue = reader.get_issue(source, number)
    if "pull_request" in issue:
        return _skip("source is a PR")
    src = _metadata(issue, source, number)
    dst = _metadata({**pr, "repository_url": base}, target, pr_number)
    changes = {}
    for key in _KEYS:
        missing = [n for n in route.get(key, []) if n.casefold() in src[key] and n.casefold() not in dst[key]]
        if missing:
            available = _names({key: client.paginated(f"{base}/{key}")}, key)
            if any(n.casefold() not in available for n in missing):
                return _skip(f"unavailable target {key}")
            changes[key] = missing
    for left, right in route.get("milestones", {}).items():
        if _milestone(left)[1] == src["milestone"] and dst["milestone"] is None:
            desired = _milestone(right)[1]
            milestone = client.request_json("GET", f"{base}/milestones/{desired}")
            if milestone.get("number") != desired or milestone.get("state") != "open":
                return _skip("target milestone unavailable")
            changes["milestone"] = desired
    context = _digest({"source": source, "number": number, "task": src, "route": route, "repo": target,
                       "pr": pr_number, "node": dst["node"], "sha": pr["head"]["sha"], "body": pr["body"]})
    return {"status": "ready" if changes else "unchanged", "reason": "", "changes": changes,
            "source": f"{source}#{number}", "target": f"{target}#{pr_number}", "context": context,
            "current": dst, "planId": _digest({"context": context, "current": dst, "changes": changes})}


def sync_cross_repo(client, config, repo, pr_number, *, live=False, confirm=None, source_client=None):
    def read():
        return plan_cross_repo(client, config, repo, pr_number, source_client=source_client)

    plan = read()
    if not live or plan["status"] != "ready":
        return plan
    if confirm != plan["planId"]:
        raise ValueError("Stale or missing cross-repo confirmation")
    expected = dict(plan["current"])
    pending = dict(plan["changes"])
    base = f"{API_BASE}/repos/{canonical_repo(repo)}/issues/{pr_number}"

    def matches(snapshot):
        return (snapshot.get("context") == plan["context"] and snapshot.get("current") == expected
                and snapshot["changes"] == pending)

    for key, value in plan["changes"].items():
        if not matches(read()):
            raise RuntimeError("Cross-repo input changed before write. Review a fresh plan.")
        pending.pop(key)
        if key == "milestone":
            expected[key] = value
            method, url = "PATCH", base
        else:
            expected[key] = sorted([*expected[key], *(n.casefold() for n in value)])
            method, url = "POST", f"{base}/{key}"

        def write():
            client.request_json(method, url, {key: value})
            return read()

        def confirm_state():
            snapshot = read()
            return snapshot if matches(snapshot) else None

        if not matches(mutate_with_readback(write, confirm_state)):
            raise RuntimeError("Unconfirmed or concurrent change. Review a fresh plan.")
    return {**plan, "status": "applied"}


def _command(args):
    if args.live != bool(args.confirm):
        raise ValueError("Use --live and --confirm together")
    config = load_manifest(args.config)
    policy = config.get("prAutomation", {}).get("crossRepo", {"enabled": False})
    validate_cross_repo(policy)
    if not policy["enabled"]:
        print(json.dumps(_skip("disabled")))
        return 0
    repo = canonical_repo(args.repo)
    clients = lru_cache(maxsize=2)(require_client)
    try:
        result = sync_cross_repo(clients(repo), config, repo, args.pr_number, live=args.live,
                                 confirm=args.confirm, source_client=clients)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps({k: v for k, v in result.items() if k not in {"current", "context"}}, sort_keys=True))
    return 0


def register_cross_repo(subcommands):
    parser = subcommands.add_parser("cross-repo", help="Mirror allowlisted task metadata onto a PR")
    sync = parser.add_subparsers(required=True).add_parser("sync")
    sync.add_argument("--config", default="project_setup.json")
    sync.add_argument("--repo", required=True)
    sync.add_argument("--pr-number", required=True, type=int)
    sync.add_argument("--confirm")
    mode = sync.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    sync.set_defaults(func=_command)
