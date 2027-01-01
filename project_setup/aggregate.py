"""Forward-only, reviewed Project projections. No deletes or implicit clears."""
from __future__ import annotations

import hashlib
import json
from time import monotonic

from .manifest import validate_manifest


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def plan(config, store, content=None):
    validate_manifest(config)
    if config.get("profile") != "aggregate":
        raise ValueError("Explicit aggregate profile required")
    if content is not None and (not isinstance(content, str) or not content.strip()):
        raise ValueError("A targeted run requires a content node ID")
    spec = config["aggregate"]
    target = spec["destination"]["nodeId"]
    store.verify(spec)
    existing = store.items(target, content)
    changes, conflicts = [], []
    seen = set()
    skipped = 0
    for source in spec["sources"]:
        origin = source["project"]["nodeId"]
        allowed = {name.casefold() for name in source["repositories"]}
        for node, row in sorted(store.items(origin, content).items()):
            if content is not None and content != node:
                raise RuntimeError("Targeted query returned unrelated content")
            if row["repo"].casefold() not in allowed or row["archived"]:
                skipped += 1
                continue
            if node in seen:
                raise ValueError("Multiple source authorities for one content ID")
            seen.add(node)
            old = existing.get(node)
            if old and (old["archived"] or old["repo"].casefold() != row["repo"].casefold()):
                conflicts.append([node, "archived or conflicting destination"])
                continue
            operations = []
            for mapping in source["fields"]:
                left, right = mapping["from"]["id"], mapping["to"]["id"]
                value = row["values"].get(left)
                before = old["values"].get(right) if old else None
                if value is None:
                    if mapping["clear"] != "when_source_empty" or before is None:
                        continue
                elif "options" in mapping:
                    if value not in mapping["options"]:
                        conflicts.append([node, left, "unmapped option"])
                        continue
                    value = mapping["options"][value]
                if value != before:
                    operations.append({"field": right, "kind": mapping["to"]["type"],
                                       "before": before, "after": value})
            if operations or old is None:
                changes.append({"content": node, "source": origin, "source_hash": fingerprint(row),
                                "target_item": old["id"] if old else None, "fields": operations})
            else:
                skipped += 1
    if content and content not in seen:
        conflicts.append([content, "no authorized source"])
    result = {"target": target, "config_hash": fingerprint(config), "content": content,
              "changes": changes, "conflicts": conflicts, "skipped": skipped}
    return {**result, "plan_id": fingerprint(result)}


def reconcile(config, store, *, content=None, confirm=None):
    """Recompute a plan on every invocation. No confirmation means dry-run."""
    start = monotonic()
    result = plan(config, store, content)
    writes = 0
    if confirm is not None:
        if confirm != result["plan_id"] or result["conflicts"]:
            raise ValueError("Stale or conflicting projection. Review a fresh plan.")
        target = result["target"]
        for change in result["changes"]:
            node = change["content"]
            item_id = change["target_item"]
            for op in ([None] if item_id is None else []) + change["fields"]:
                source = store.items(change["source"], node).get(node)
                if fingerprint(source) != change["source_hash"]:
                    raise RuntimeError("Source changed during projection")
                old = store.items(target, node).get(node)
                if op is None:
                    if old is not None:
                        raise RuntimeError("Concurrent Project membership change")
                    item_id = store.add(target, node)
                else:
                    if (not old or old["archived"] or old["id"] != item_id
                            or old["repo"].casefold() != source["repo"].casefold()
                            or old["values"].get(op["field"]) != op["before"]):
                        raise RuntimeError("Destination changed during projection")
                    store.assign(target, item_id, node, op)
                writes += 1
    return {**result, "writes": writes, "dry_run": confirm is None,
            "duration_ms": round((monotonic()-start)*1000, 2), "api": dict(store.metrics)}


def register_aggregate(commands):
    parser = commands.add_parser("aggregate", help="Plan or confirm a forward Project projection")
    parser.add_argument("--config", default="project_setup.json")
    parser.add_argument("--repo", required=True, help="Repository for installation authentication")
    parser.add_argument("--content", help="One issue or PR node ID")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--confirm")
    parser.set_defaults(func=run)


def run(args):
    from .aggregate_api import Board
    from .github import require_project_client
    from .manifest import load_manifest
    config = load_manifest(args.config)
    if args.live != bool(args.confirm) or config.get("profile") != "aggregate":
        raise ValueError("Use aggregate profile and supply --live and --confirm together")
    if args.repo.casefold() not in {r.casefold() for s in config["aggregate"]["sources"] for r in s["repositories"]}:
        raise ValueError("Repository outside the configured sources")
    store = Board(require_project_client(args.repo, aggregate_config=config))
    result = reconcile(config, store, content=args.content, confirm=args.confirm)
    for change in result["changes"]:
        for op in change["fields"]:
            if op["kind"] == "text":
                for side in ("before", "after"):
                    if op[side] is not None:
                        op[side] = {"redacted_sha256": fingerprint(op[side])}
    print(json.dumps(result, sort_keys=True))
    return 1 if result["conflicts"] else 0
