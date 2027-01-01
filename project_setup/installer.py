from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import shutil

from .manifest import PROFILES, load_manifest, migrate, read_object


CORE_TEMPLATE_FILES = (
    ".env.example",
    "Makefile",
    "AI_SETUP_GUIDE.md",
    ".github/ISSUE_TEMPLATE/bug-report.yml",
    ".github/ISSUE_TEMPLATE/task-sub-issue.yml",
    ".github/ISSUE_TEMPLATE/user-story.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/pull_request_template.md",
    ".github/workflows/auto-label.yml",
    ".github/workflows/issue-dependencies.yml",
    ".github/workflows/qa-source-branch.yml",
    ".github/workflows/main-source-branch.yml",
    ".github/workflows/pr-metadata.yml",
    ".github/workflows/pr-sync.yml",
    ".github/workflows/project-setup.yml",
    ".github/workflows/rulesets.yml",
    "config/project/labels.json",
    "config/project/milestones.json",
    "config/project/project-definition.json",
    "config/governance/rulesets.json",
    "config/stories/backlog-manifest.json",
    "project_setup.json",
    "project_setup/manifest.schema.json",
    "scripts/validation/repo_quality.py",
    "scripts/validation/validate_pr_body.py",
)

LICENSE_TEMPLATE_FILES = (
    ("LICENSE", "licenses/project_setup/LICENSE"),
    ("NOTICE", "licenses/project_setup/NOTICE"),
)

PROFILE_FILES = {name: () for name in PROFILES}


@dataclass(frozen=True)
class InstallResult:
    copied: tuple[str, ...]
    skipped: tuple[str, ...]


def source_root_from_package() -> Path:
    return Path(__file__).resolve().parents[1]


def package_files(source_root: Path) -> tuple[tuple[str, str], ...]:
    package_root = source_root / "project_setup"
    return tuple(
        (relative, relative)
        for relative in (
            str(path.relative_to(source_root)).replace("\\", "/")
            for path in sorted(package_root.glob("*.py"))
        )
    )


def template_files(source_root: Path, profile: str) -> tuple[tuple[str, str], ...]:
    if profile not in PROFILE_FILES:
        raise ValueError(f"Unknown profile '{profile}'. Available profiles: {', '.join(PROFILE_FILES)}")
    core = tuple((path, path) for path in CORE_TEMPLATE_FILES)
    return (*core, *LICENSE_TEMPLATE_FILES, *package_files(source_root), *PROFILE_FILES[profile])


def install_repository(
    target: str | Path,
    *,
    source: str | Path | None = None,
    profile: str = "core",
    aggregate_file: str | Path | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> InstallResult:
    source_root = Path(source).resolve() if source else source_root_from_package()
    target_root = Path(target).resolve()
    if target_root.exists() and not target_root.is_dir():
        raise ValueError(f"Target is not a directory: {target_root}")
    files = template_files(source_root, profile)
    if (profile == "aggregate") != (aggregate_file is not None):
        raise ValueError("--profile aggregate and --aggregate-file must be supplied together")
    template = load_manifest(source_root / "project_setup.json")
    if template.get("profile", "core") != "core":
        raise ValueError("Use a core source template to avoid copying existing aggregate ownership")
    manifest = None
    if aggregate_file is not None:
        manifest = migrate(template, read_object(aggregate_file))
        existing = target_root / "project_setup.json"
        if existing.exists() and not force and load_manifest(existing).get("aggregate") != manifest["aggregate"]:
            raise ValueError("Existing target ownership differs. Review config migrate output before installation.")
    if not dry_run:
        target_root.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    skipped: list[str] = []
    for source_relative, destination_relative in files:
        source_path = source_root / source_relative
        destination = target_root / destination_relative
        if not source_path.is_file():
            raise FileNotFoundError(
                f"Project setup template is missing: {source_path}. "
                "Restore the source file before retrying the installation."
            )
        if destination.exists() and not force:
            skipped.append(destination_relative)
            print(f"skipped existing: {destination_relative}")
            if destination_relative in {"Makefile", ".env.example", "AI_SETUP_GUIDE.md"}:
                print(
                    f"  Review the installed template manually before merging it into the existing {destination_relative}. "
                    "Use --force only after reviewing the differences."
                )
            continue
        if dry_run:
            copied.append(destination_relative)
            print(f"[DRY-RUN] Would copy: {destination_relative}")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination_relative == "project_setup.json" and manifest is not None:
            destination.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        else:
            shutil.copy2(source_path, destination)
        copied.append(destination_relative)
        print(f"copied: {destination_relative}")

    print(f"Project setup installation finished: copied={len(copied)}, skipped={len(skipped)}")
    if ".env.example" in copied:
        print("Next: copy .env.example to .env, configure only required values, and run `make doctor`.")
    return InstallResult(tuple(copied), tuple(skipped))
