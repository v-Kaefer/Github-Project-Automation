"""Reviewable, append-free documentation suggestions derived only from evidence."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from .knowledge import diff_paths, safe_path, select_context


def revision(root, ref):
    result = subprocess.run(["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
                            cwd=root, capture_output=True, env=os.environ.copy())
    value = result.stdout.decode("ascii").strip()
    if result.returncode or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
        raise ValueError("Invalid local revision")
    return value


def draft(root, *, base, head="HEAD", pr=None, apply=False):
    if pr and not re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*", pr):
        raise ValueError("Expected a GitHub PR URL")
    start, end = revision(root, base), revision(root, head)
    paths = [p for p in diff_paths(root, start, end) if not p.startswith("docs/drafts/")]
    context = select_context(root, paths)
    evidence = {"schemaVersion": 1, "base": start, "head": end, "pr": pr, **context}
    data = json.dumps(evidence, ensure_ascii=True, sort_keys=True, indent=2)
    # Literal code block keeps untrusted path names out of Markdown links and directives.
    section = "\n".join("    " + line for line in data.splitlines())
    body = ("# Documentation review\n\n## Local diff and supplied PR reference\n\n" + section
            + "\n\n## Human review\n\n- [ ] Verify the PR and the changed paths.\n"
              "- [ ] Review selected pages and assign unmapped paths.\n"
              "- [ ] Record decisions and lessons only where supported by evidence.\n")
    digest = hashlib.sha256(body.encode()).hexdigest()
    name = f"docs/drafts/{digest}.md"
    path = safe_path(root, name)
    status = "preview"
    if not paths:
        status = "empty"
    elif path.exists():
        status = "unchanged" if path.is_file() and path.read_bytes() == body.encode() else "human-edit"
    elif apply:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8", newline="\n") as out:
                out.write(body)
        except FileExistsError:
            status = "concurrent-edit"
        else:
            status = "created"
    return {**evidence, "draft": name if paths else None, "status": status, "dryRun": not apply}


def _command(args):
    result = draft(args.root, base=args.diff, head=args.head, pr=args.pr, apply=args.apply)
    print(json.dumps(result, sort_keys=True))
    return 1 if result["status"] in ("human-edit", "concurrent-edit") else 0


def register_draft(commands):
    parser = commands.add_parser("draft", help="Suggest documentation updates for a local commit range")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--diff", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--pr", help="Optional GitHub PR URL provided as evidence")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Create one new local Markdown draft")
    mode.add_argument("--dry-run", action="store_true")
    parser.set_defaults(func=_command)
