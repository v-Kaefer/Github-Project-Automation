"""Offline manifest validation. Template releases and schema versions are independent."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re
from typing import Any

SCHEMA_VERSION = 1
PROFILES = ("core", "aggregate")
FILES = ("labelsFile", "milestonesFile", "projectDefinitionFile", "backlogManifestFile")
FIELD_TYPES = ("single_select", "iteration", "text", "number", "date")
OWNER = r"[a-zA-Z0-9][a-zA-Z0-9-]*"
REPOSITORY = rf"{OWNER}/[a-zA-Z0-9_.-]+"
PR_FLAGS = {
    "sync": ("enabled", "syncLabels", "syncMilestone", "syncAssignees", "assignAuthorWhenTaskUnassigned",
             "linkSubissues", "syncProject", "skipPromotionPullRequests"),
    "relatedPrs": ("enabled", "includeBranchMatches", "includeBodyReferences", "inheritBodyReferences"),
}
DEFAULT_FLAGS = ("dryRun", "runLabels", "runMilestones", "runProjectCreation", "runIssueGeneration", "linkSubissues")


def _unique(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_number(value: str) -> None:
    raise ValueError(f"Invalid JSON number: {value}")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid_number(value)
    return number


def read_object(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique,
                      parse_constant=_invalid_number, parse_float=_finite_float)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _object(value: Any, path: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required + optional)
    if missing:
        raise ValueError(f"{path} missing: {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{path} unknown keys: {', '.join(sorted(extra))}")


def _identifier(value: Any, path: str, pattern: str = r"\S+") -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"{path} must be a non-empty identifier matching {pattern}")
    return value


def _entries(value: Any, path: str) -> list:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{path} must be a non-empty array")
    return value


def _project(value: Any, path: str) -> tuple[str, tuple[str, int]]:
    _object(value, path, ("nodeId", "owner", "number"))
    node = _identifier(value["nodeId"], f"{path}.nodeId")
    owner = _identifier(value["owner"], f"{path}.owner", OWNER)
    number = value["number"]
    if type(number) is not int or number < 1:
        raise ValueError(f"{path}.number must be a positive integer")
    return node, (owner.casefold(), number)


def _field(value: Any, path: str) -> str:
    _object(value, path, ("id", "type"))
    if value["type"] not in FIELD_TYPES:
        raise ValueError(f"{path}.type must be one of {FIELD_TYPES}")
    return _identifier(value["id"], f"{path}.id")


def _mappings(fields: Any, path: str, target_types: dict[str, str]) -> None:
    sources: set[str] = set()
    targets: set[str] = set()
    for i, mapping in enumerate(_entries(fields, path)):
        key = f"{path}[{i}]"
        _object(mapping, key, ("from", "to", "ownership", "clear"), ("options",))
        source = _field(mapping["from"], f"{key}.from")
        target = _field(mapping["to"], f"{key}.to")
        if source in sources or target in targets:
            raise ValueError(f"{key} duplicate source or destination field within this authority")
        sources.add(source)
        targets.add(target)
        kind = mapping["from"]["type"]
        if mapping["to"]["type"] != kind or target_types.setdefault(target, kind) != kind:
            raise ValueError(f"{key} incompatible field types")
        if mapping["ownership"] != "source":
            raise ValueError(f"{key}.ownership must be source. Omit unmanaged fields.")
        if mapping["clear"] not in ("preserve", "when_source_empty"):
            raise ValueError(f"{key}.clear must be preserve or when_source_empty")
        if kind in ("single_select", "iteration"):
            options = mapping.get("options")
            if not isinstance(options, dict) or not options:
                raise ValueError(f"{key}.options must map source IDs to destination IDs")
            for left, right in options.items():
                _identifier(left, f"{key}.options key")
                _identifier(right, f"{key}.options[{left}]")
        elif "options" in mapping:
            raise ValueError(f"{key}.options is not allowed for {kind}")


def validate_aggregate(value: Any) -> None:
    _object(value, "aggregate", ("destination", "sources"))
    destination, address = _project(value["destination"], "aggregate.destination")
    nodes = {destination}
    addresses = {address}
    repositories: set[str] = set()
    target_types: dict[str, str] = {}
    for i, source in enumerate(_entries(value["sources"], "aggregate.sources")):
        key = f"aggregate.sources[{i}]"
        _object(source, key, ("project", "repositories", "fields"))
        node, address = _project(source["project"], f"{key}.project")
        if node in nodes or address in addresses:
            raise ValueError(f"{key}.project duplicate or feedback into the destination")
        nodes.add(node)
        addresses.add(address)
        for repo in _entries(source["repositories"], f"{key}.repositories"):
            identity = _identifier(repo, f"{key}.repositories", REPOSITORY).casefold()
            if identity.split("/")[1] in (".", "..") or identity in repositories:
                raise ValueError(f"{key}.repositories invalid or duplicate repository authority: {repo}")
            repositories.add(identity)
        _mappings(source["fields"], f"{key}.fields", target_types)


def validate_manifest(config: dict, *, partial: bool = False) -> None:
    if not isinstance(config, dict):
        raise ValueError("project_setup.json must be an object")
    versioned = "schemaVersion" in config
    if not versioned:
        if "aggregate" in config or "profile" in config:
            raise ValueError("profile and aggregate require schemaVersion 1")
        if partial:
            return  # Existing PR-only configurations need no setup file paths.
    else:
        if type(config["schemaVersion"]) is not int or config["schemaVersion"] != SCHEMA_VERSION:
            raise ValueError("Unsupported schemaVersion. Expected integer 1.")
        if config.get("profile") not in PROFILES:
            raise ValueError("profile must be core or aggregate")
        if config["profile"] == "aggregate":
            validate_aggregate(config.get("aggregate"))
        elif "aggregate" in config:
            raise ValueError("aggregate requires explicit profile aggregate")
        defaults = config.get("defaults", {})
        _object(defaults, "defaults", (), DEFAULT_FLAGS)
        for name, value in defaults.items():
            if type(value) is not bool:
                raise ValueError(f"defaults.{name} must be boolean")
        for name in ("prAutomation", "governance"):
            if not isinstance(config.get(name, {}), dict):
                raise ValueError(f"{name} must be an object")
        for name, flags in PR_FLAGS.items():
            section = config.get("prAutomation", {}).get(name, {})
            if not isinstance(section, dict):
                raise ValueError(f"prAutomation.{name} must be an object")
            for flag in flags:
                if flag in section and type(section[flag]) is not bool:
                    raise ValueError(f"prAutomation.{name}.{flag} must be boolean")
        for key in ("version", "secretName"):
            if key in config and (not isinstance(config[key], str) or not config[key].strip()):
                raise ValueError(f"{key} must be a non-empty string")
        governance = config.get("governance", {})
        if "rulesetsFile" in governance:
            path = governance["rulesetsFile"]
            if not isinstance(path, str) or not path.strip():
                raise ValueError("governance.rulesetsFile must be a non-empty path")
    automation = config.get("prAutomation", {})
    if isinstance(automation, dict) and "crossRepo" in automation:
        from .cross_repo import validate_cross_repo
        if not versioned:
            raise ValueError("crossRepo requires schemaVersion 1")
        validate_cross_repo(automation["crossRepo"])
    if versioned and "lifecycleVersion" in automation.get("sync", {}):
        lifecycle = automation["sync"]["lifecycleVersion"]
        if type(lifecycle) is not int or lifecycle != 1:
            raise ValueError("lifecycleVersion requires integer 1 and schemaVersion 1")
    missing = [key for key in FILES if key not in config]
    if missing:
        raise ValueError(f"project setup config is missing: {', '.join(missing)}")
    for key in FILES:
        if not isinstance(config[key], str) or not config[key].strip():
            raise ValueError(f"{key} must be a non-empty path")


def load_manifest(path: str | Path, *, partial: bool = False) -> dict:
    config = read_object(path)
    validate_manifest(config, partial=partial)
    return config


def migrate(config: dict, aggregate: dict | None = None) -> dict:
    """Return a validated copy. Never replace existing ownership implicitly."""
    validate_manifest(config)
    result = deepcopy(config)
    result.setdefault("schemaVersion", SCHEMA_VERSION)
    result.setdefault("profile", "core")
    if aggregate is not None:
        if "aggregate" in result and result["aggregate"] != aggregate:
            raise ValueError("Refusing to replace existing aggregate ownership")
        result.update(profile="aggregate", aggregate=deepcopy(aggregate))
    validate_manifest(result)
    # Programmatic callers must also produce reloadable JSON.
    json.dumps(result, allow_nan=False)
    return result


def resolve_ownership(config: dict, repository: str, project_id: str, field_id: str) -> dict | None:
    """Return a forward mapping only for the exact allowlisted source and field."""
    validate_manifest(config)
    if config.get("profile") != "aggregate":
        return None
    # Reject invalid repository syntax before casefold can map Unicode aliases to ASCII.
    if not isinstance(repository, str) or not re.fullmatch(REPOSITORY, repository):
        return None
    aggregate = config["aggregate"]
    for source in aggregate["sources"]:
        if source["project"]["nodeId"] != project_id:
            continue
        if repository.casefold() not in {repo.casefold() for repo in source["repositories"]}:
            return None
        for mapping in source["fields"]:
            if mapping["from"]["id"] == field_id:
                return deepcopy({"destination": aggregate["destination"], "mapping": mapping})
    return None


def describe(config: dict) -> str:
    sources = config.get("aggregate", {}).get("sources", [])
    return (
        f"schemaVersion={config.get('schemaVersion', 'legacy')} profile={config.get('profile', 'core')} "
        f"sources={len(sources)} repositories={sum(len(s['repositories']) for s in sources)} "
        f"mappings={sum(len(s['fields']) for s in sources)}"
        + (" prSyncProject=disabled" if sources else "")
    )
