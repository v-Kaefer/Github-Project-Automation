"""Opt-in, local knowledge index. Context contains references, never file contents."""
from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
import json
import os
import ntpath
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess

from .manifest import read_object

MAP = "docs/path-map.json"
KINDS = ("feature", "page", "adr", "lesson")
TEMPLATES = {
    "README.md": "# Project\n\nStart with [the documentation index](docs/INDEX.md).\n",
    "AGENTS.md": "# Repository guidance\n\nRead docs/INDEX.md and docs/STATE.md before editing.\n",
    "docs/INDEX.md": "# Index\n\n[Current state](STATE.md) · [Knowledge map](path-map.json)\n",
    "docs/STATE.md": "# Current state\n\n## Verified\n\n## Open questions\n",
    MAP: json.dumps({"schemaVersion": 1, "entries": []}, indent=2) + "\n",
}


def normalize_path(path: str, *, glob: bool = False) -> str:
    if not isinstance(path, str):
        raise ValueError("Expected a relative path string")
    parts = path.replace("\\", "/").split("/")
    for part in parts:
        literal = part.replace("*", "x").replace("?", "x") if glob else part
        reserved = ntpath.isreserved(literal) if hasattr(ntpath, "isreserved") else PureWindowsPath(literal).is_reserved()
        if (not part or part.endswith((" ", ".")) or part.casefold() == ".git"
                or re.search(r'[\x00-\x1f<>:"|]', part) or reserved
                or (not glob and ("*" in part or "?" in part))
                or (glob and ("[" in part or "]" in part or ("**" in part and part != "**")))):
            raise ValueError(f"Invalid repository path or glob: {path!r}")
    return "/".join(parts)


def _reject_link(path: Path) -> None:
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        # Deleted descendants may lie beneath a directory replaced by a file.
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Link or reparse point forbidden: {path}")


def safe_path(root: Path, relative: str) -> Path:
    path = Path(root).absolute()
    _reject_link(path)
    for part in normalize_path(relative).split("/"):
        path /= part
        _reject_link(path)
    return path


def init_knowledge(root: Path, *, dry_run: bool = True) -> dict:
    targets = {name: safe_path(root, name) for name in TEMPLATES}
    for path in targets.values():
        if path.exists() and not path.is_file():
            raise ValueError(f"Expected file: {path}")
    skipped = [name for name, path in targets.items() if path.exists()]
    created = [name for name in targets if name not in skipped]
    if not dry_run:
        for name in created:
            path = targets[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(TEMPLATES[name])
    return {"dryRun": dry_run, "created": created, "skipped": skipped}


def _strings(values: list, field: str) -> list[str]:
    if (not isinstance(values, list) or not all(isinstance(v, str) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"{field} must be a list of unique strings")
    return values


def load_knowledge(root: Path) -> dict:
    for name in TEMPLATES:
        if not safe_path(root, name).is_file():
            raise ValueError(f"Missing knowledge file: {name}")
    data = read_object(safe_path(root, MAP))
    if (set(data) != {"schemaVersion", "entries"} or type(data["schemaVersion"]) is not int
            or data["schemaVersion"] != 1 or not isinstance(data["entries"], list)):
        raise ValueError("Expected knowledge schemaVersion 1 and entries array")
    entries = {}
    for item in data["entries"]:
        if not isinstance(item, dict) or set(item) != {"id", "kind", "document", "paths", "refs"}:
            raise ValueError("Expected id, kind, document, paths and refs in each knowledge entry")
        key = item["id"]
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", key)
                or key in entries or item["kind"] not in KINDS):
            raise ValueError(f"Invalid kind or duplicate/invalid ID: {key!r}")
        doc = normalize_path(item["document"])
        if not doc.endswith(".md") or not safe_path(root, doc).is_file():
            raise ValueError(f"{key}: missing or invalid Markdown document {doc}")
        paths = [normalize_path(p, glob=True) for p in _strings(item["paths"], f"{key}.paths")]
        entries[key] = {**item, "document": doc, "paths": _strings(paths, f"{key}.paths")}
    for key, entry in entries.items():
        for ref in _strings(entry["refs"], f"{key}.refs"):
            if ref not in entries:
                raise ValueError(f"{key}: unknown reference {ref}")
    return entries


def _matches(pattern: str, path: str) -> bool:
    # Track reachable path offsets so repeated ** cannot cause exponential backtracking.
    parts = path.split("/")
    offsets = {0}
    for token in pattern.split("/"):
        if token == "**":
            offsets = range(min(offsets), len(parts) + 1)
        else:
            offsets = {i + 1 for i in offsets if i < len(parts) and fnmatchcase(parts[i], token)}
        if not offsets:
            return False
    return len(parts) in offsets


def _rank(pattern: str) -> tuple:
    parts = pattern.split("/")
    wildcards = pattern.count("*") + pattern.count("?")
    return (wildcards == 0, sum("*" not in p and "?" not in p for p in parts),
            sum(len(p) for p in parts) - wildcards, -parts.count("**"), -wildcards)


def select_context(root: Path, paths: Iterable[str]) -> dict:
    entries = load_knowledge(root)
    paths = sorted({normalize_path(p) for p in paths})
    matches = {}
    for path in paths:
        safe_path(root, path)  # A removed file is valid, a link is not.
        hits = [(_rank(pattern), key) for key, item in entries.items()
                for pattern in item["paths"] if _matches(pattern, path)]
        if hits:
            best = max(hits)[0]
            matches[path] = sorted({key for rank, key in hits if rank == best})
    pending = [key for keys in matches.values() for key in keys]
    selected = set()
    while pending:
        key = pending.pop()
        if key not in selected:
            selected.add(key)
            pending.extend(entries[key]["refs"])
    return {"paths": paths, "matches": matches, "unmapped": sorted(set(paths) - matches.keys()),
            "ids": sorted(selected), "documents": sorted({entries[k]["document"] for k in selected})}


def diff_paths(root: Path, base: str, head: str = "HEAD") -> list[str]:
    def git(*args: str) -> bytes:
        result = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, env=os.environ.copy())
        if result.returncode:
            raise ValueError("Cannot resolve knowledge diff. Check repository and local commit refs.")
        return result.stdout

    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("--root must be the Git worktree root")
    commits = [git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
               for ref in (base, head)]
    # Disable rename folding so both the old and new feature receive context.
    result = git("diff", "--name-only", "--no-renames", "--no-ext-diff", "--no-textconv", "-z", *commits, "--")
    return [normalize_path(p.decode("utf-8")) for p in result.split(b"\0") if p]


def _command(args) -> int:
    if args.knowledge_command == "init":
        result = init_knowledge(args.root, dry_run=not args.apply)
    elif args.knowledge_command == "validate":
        result = {"valid": True, "ids": sorted(load_knowledge(args.root))}
    else:
        if args.diff is not None:
            paths = args.paths + diff_paths(args.root, args.diff, args.head or "HEAD")
        elif args.head is not None or not args.paths:
            raise ValueError("Supply paths or --diff BASE [--head HEAD]")
        else:
            paths = args.paths
        result = select_context(args.root, paths)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def register_knowledge(subcommands) -> None:
    parser = subcommands.add_parser("knowledge", help="Manage optional local knowledge documents")
    commands = parser.add_subparsers(dest="knowledge_command", required=True)
    from .knowledge_draft import register_draft
    register_draft(commands)
    for action in ("init", "validate", "context"):
        command = commands.add_parser(action)
        command.add_argument("--root", type=Path, default=Path("."))
        if action == "init":
            mode = command.add_mutually_exclusive_group()
            mode.add_argument("--apply", action="store_true", help="Create missing files only")
            mode.add_argument("--dry-run", action="store_true", help="Preview only (default)")
        if action == "context":
            command.add_argument("--diff", metavar="BASE")
            command.add_argument("--head", help="Compare BASE to this commit (default HEAD)")
            command.add_argument("paths", nargs="*")
        command.set_defaults(func=_command)
