from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import sys

from .aggregate import register_aggregate
from .auto_label import apply_auto_labels
from .cross_repo import register_cross_repo
from .dependencies import register_dependencies
from .discovery import SUPPORTED_PROJECT_TYPES, run_discovery
from .github import (
    GitHubClient,
    GitHubRequestError,
    get_gh_auth_status,
    get_project_pat,
    get_token,
    get_token_source,
    load_env_file,
    project_auth_available,
    require_client,
    require_project_client,
)
from .guard import register_guard
from .installer import PROFILE_FILES, install_repository
from .issue_milestones import sync_issue_milestones
from .issues import generate_issues
from .knowledge import register_knowledge
from .labels import sync_labels
from .manifest import describe, load_manifest, migrate, read_object, resolve_ownership
from .milestones import sync_milestones
from .project import (
    OWNER_TYPES,
    configured_owner_type,
    create_project,
    load_project_definition,
    sync_project,
)
from .pr_validation import upsert_validation_comment, validate_pull_request
from .runner import load_project_setup_config, run_project_setup
from .queueing import register_queue
from .rulesets import apply_rulesets, plan_rulesets


def repo_arg(value: str | None) -> str:
    repository = value or os.getenv("GITHUB_REPOSITORY")
    if not repository:
        raise SystemExit(
            "Missing target repository.\n"
            "Fix: pass `--repo owner/repository`, use `REPO=owner/repository` with Make, "
            "or set GITHUB_REPOSITORY in .env."
        )
    return repository


def optional_client(repo: str) -> GitHubClient | None:
    return GitHubClient(token) if (token := get_token(repo)) else None


def cmd_rulesets_plan(args: argparse.Namespace) -> int:
    repository = repo_arg(args.repo)
    plan_rulesets(require_client(repository), repository, args.file)
    return 0


def cmd_rulesets_apply(args: argparse.Namespace) -> int:
    if not args.live or not args.confirm:
        raise SystemExit("Rulesets are never applied by default. Use --live --confirm <plan-id> after reviewing `rulesets plan`.")
    repository = repo_arg(args.repo)
    apply_rulesets(require_client(repository), repository, args.file, args.confirm or "")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    config = load_manifest(args.config)
    if args.config_command == "validate":
        print(describe(config))
    elif args.config_command == "ownership":
        match = resolve_ownership(config, args.repo, args.project_id, args.field_id)
        print(json.dumps({"managed": match is not None, **(match or {})}, sort_keys=True))
    else:
        definition = read_object(args.aggregate_file) if args.aggregate_file else None
        print(json.dumps(migrate(config, definition), indent=2))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    install_repository(
        args.target,
        source=args.source,
        profile=args.profile,
        aggregate_file=args.aggregate_file,
        force=args.force,
        dry_run=args.dry_run,
    )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    environment_path = load_env_file()
    project_pat = get_project_pat()
    github_token, token_source = get_token_source(os.getenv("GITHUB_REPOSITORY"), mint=False)
    gh_status = get_gh_auth_status()
    failures = 0
    owner_type_error: str | None = None
    try:
        project_owner_type = configured_owner_type()
    except ValueError as exc:
        project_owner_type = None
        owner_type_error = str(exc)
        failures += 1

    print("==> Environment")
    print("python_module=project_setup")
    print(f"operating_system={platform.system()} {platform.release()}")
    print(f"python_executable={sys.executable}")
    print(f"working_directory={Path.cwd()}")
    print(f"env_file={environment_path or (Path.cwd() / '.env')} exists={'yes' if environment_path else 'no'}")
    print(f"github_repository={os.getenv('GITHUB_REPOSITORY') or 'missing'}")
    print(f"project_owner_type={project_owner_type or 'auto-detect'}")
    print(f"github_token={'configured' if github_token else 'missing'} source={token_source}")
    print(f"github_app={'configured' if os.getenv('PROJECT_SETUP_APP_ID') else 'missing'}")
    print(f"project_setup_pat={'configured' if project_pat else 'missing'}")
    print(f"gh_cli={'installed' if gh_status.installed else 'missing'}")
    print(f"gh_auth={'valid' if gh_status.authenticated else 'invalid' if gh_status.installed else 'not-installed'}")
    print(f"gh_auth_detail={gh_status.detail}")

    if owner_type_error:
        print(f"ERROR: invalid PROJECT_SETUP_OWNER_TYPE: {owner_type_error}")
        print("  Fix: set PROJECT_SETUP_OWNER_TYPE=user or PROJECT_SETUP_OWNER_TYPE=organization, or leave it empty for auto-detection.")
    if os.name == "nt":
        print("INFO: Windows detected. The Makefile selects `python` by default and does not require Unix `test` commands.")
    if not environment_path:
        print("WARNING: .env was not found.")
        print("  Fix: copy .env.example to .env and fill only the values required for your workflow.")
    if gh_status.installed and not gh_status.authenticated:
        print("WARNING: GitHub CLI is installed but its authentication is invalid.")
        print("  Fix: run `gh auth login`, or continue with a valid token configured in .env.")
    if token_source == "github-app-configured":
        print("INFO: GitHub App credentials configured. Installation access was not tested.")
    elif not github_token:
        print("WARNING: no GitHub authentication is available for live repository operations.")
        print("  Fix: configure the recommended GitHub App, set PROJECT_SETUP_PAT/GITHUB_TOKEN/GH_TOKEN, or run `gh auth login`.")
    if not project_pat:
        print("INFO: GitHub App authentication is recommended for Projects v2 and governance. PROJECT_SETUP_PAT remains a fallback.")

    print("==> Configuration")
    print(f"config={config_path.resolve()}")
    print(f"config_exists={'yes' if config_path.is_file() else 'no'}")
    if not config_path.is_file():
        print(f"ERROR: configuration file is missing: {config_path}")
        print("  Fix: restore project_setup.json or pass --config <path>.")
        return 1

    try:
        config = load_project_setup_config(str(config_path))
    except (OSError, ValueError) as exc:
        print(f"ERROR: configuration could not be loaded: {exc}")
        print("  Fix: correct project_setup.json and run `make doctor` again.")
        return 1

    print(describe(config))
    for key in ("labelsFile", "milestonesFile", "projectDefinitionFile", "backlogManifestFile"):
        path = Path(config[key])
        exists = path.is_file()
        print(f"{key}={path} exists={'yes' if exists else 'no'}")
        if not exists:
            failures += 1
            print(f"  ERROR: referenced file is missing: {path}")
            print(f"  Fix: create the file or update `{key}` in {config_path}.")

    defaults = config.get("defaults", {})
    app_available = token_source in ("github-app", "github-app-configured")
    pat_available = project_pat and token_source != "github-app-missing"
    if defaults.get("runProjectCreation", False) and not (app_available or pat_available):
        failures += 1
        print("ERROR: runProjectCreation requires GitHub App credentials or PROJECT_SETUP_PAT.")
        print("  Fix: configure the selected credential or disable runProjectCreation.")

    if failures:
        print(f"Doctor found {failures} blocking problem(s). No GitHub API changes were made.")
        return 1
    print("Doctor completed. Local files are valid; no GitHub API changes were made.")
    return 0


def cmd_labels_sync(args: argparse.Namespace) -> int:
    repository = repo_arg(args.repo)
    sync_labels(GitHubClient("") if args.dry_run else require_client(repository), repository, args.file, args.dry_run)
    return 0


def cmd_milestones_sync(args: argparse.Namespace) -> int:
    repository = repo_arg(args.repo)
    sync_milestones(GitHubClient("") if args.dry_run else require_client(repository), repository, args.file, args.dry_run)
    return 0


def cmd_issues_generate(args: argparse.Namespace) -> int:
    repository = repo_arg(args.repo)
    generate_issues(
        None if args.dry_run else require_client(repository),
        repository,
        args.file,
        args.dry_run,
        args.link_subissues,
    )
    return 0


def cmd_project_create(args: argparse.Namespace) -> int:
    client = GitHubClient("") if args.dry_run else require_project_client(repo_arg(args.repo))
    create_project(
        client,
        repo_arg(args.repo),
        args.file,
        args.dry_run,
        owner_type=args.owner_type,
    )
    return 0


def cmd_project_sync(args: argparse.Namespace) -> int:
    repository = repo_arg(args.repo)
    if args.dry_run and not project_auth_available():
        definition = load_project_definition(args.file)
        target_owner = args.owner or repository.split("/", 1)[0]
        owner_type = configured_owner_type(args.owner_type)
        print("[DRY-RUN] Offline Project v2 preview; selected Project credentials are unavailable.")
        print(f"- owner: {target_owner}")
        print(f"- owner type: {owner_type or 'auto-detect during authenticated execution'}")
        print(f"- project number: {args.project_number}")
        print(f"- repository: {repository}")
        print(f"- issue state: {args.issue_state}")
        for field in definition.get("fields", []):
            print(f"- configured field: {field['name']} ({field['type']})")
        print("Remote Project fields, items, and issues were not queried.")
        print("Fix: configure GitHub App credentials or PROJECT_SETUP_PAT in the selected auth mode for a remote dry-run comparison.")
        return 0
    sync_project(
        require_project_client(repository),
        repository,
        args.file,
        args.project_number,
        owner=args.owner,
        issue_state=args.issue_state,
        dry_run=args.dry_run,
        owner_type=args.owner_type,
    )
    return 0


def cmd_issue_milestones_sync(args: argparse.Namespace) -> int:
    repository = repo_arg(args.repo)
    sync_issue_milestones(require_client(repository), repository, args.clear_not_planned, args.dry_run)
    return 0


def cmd_auto_label_apply(args: argparse.Namespace) -> int:
    event_path = args.event_path or os.getenv("GITHUB_EVENT_PATH")
    if not event_path:
        raise SystemExit(
            "Missing GitHub event payload.\n"
            "Fix: pass --event-path <file> locally. GitHub Actions provides GITHUB_EVENT_PATH automatically."
        )
    repository = repo_arg(args.repo)
    return apply_auto_labels(repository, event_path, args.labels_file, optional_client(repository), args.dry_run)


def cmd_validate_pr(args: argparse.Namespace) -> int:
    body = args.body
    if args.body_file:
        body = Path(args.body_file).read_text(encoding="utf-8")
    if body is None:
        body = os.getenv("PR_BODY", "")
    findings = validate_pull_request(args.branch, body, args.base_branch)
    for finding in findings:
        print(f"{finding.section}: {finding.problem}")
        print(f"  Fix: {finding.fix}")
    if args.comment:
        repository = repo_arg(args.repo)
        if not args.pr_number:
            raise SystemExit("--comment requires --pr-number")
        upsert_validation_comment(require_client(repository), repository, args.pr_number, findings)
    return 1 if findings else 0


def cmd_apply(args: argparse.Namespace) -> int:
    config = load_project_setup_config(args.config)
    defaults = config.get("defaults", {})
    values = {
        "dry_run": args.dry_run,
        "run_labels": args.run_labels if args.run_labels is not None else defaults.get("runLabels", True),
        "run_milestones": args.run_milestones if args.run_milestones is not None else defaults.get("runMilestones", True),
        "run_project_creation": args.run_project_creation if args.run_project_creation is not None else defaults.get("runProjectCreation", False),
        "run_issue_generation": args.run_issue_generation if args.run_issue_generation is not None else defaults.get("runIssueGeneration", False),
        "link_subissues": args.link_subissues if args.link_subissues is not None else defaults.get("linkSubissues", False),
        "owner_type": args.owner_type,
    }
    repository = repo_arg(args.repo)
    if values["dry_run"]:
        client = GitHubClient("")
    elif values["run_project_creation"]:
        client = require_project_client(repository)
    else:
        client = require_client(repository)
    run_project_setup(client, repository, config, **values)
    return 0


def add_bool_pair(parser: argparse.ArgumentParser, name: str, destination: str, help_text: str) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(f"--{name}", dest=destination, action="store_true", default=None, help=help_text)
    group.add_argument(f"--skip-{name.removeprefix('run-')}", dest=destination, action="store_false")


def add_execution_mode(parser: argparse.ArgumentParser, *, default_dry_run: bool = True) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="dry_run", action="store_true", help="Preview without writing changes")
    mode.add_argument(
        "--live",
        "--no-dry-run",
        dest="dry_run",
        action="store_false",
        help="Apply changes; --no-dry-run is kept as a compatibility alias",
    )
    parser.set_defaults(dry_run=default_dry_run)


def add_owner_type_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--owner-type",
        choices=OWNER_TYPES,
        default=None,
        help="Project v2 owner namespace: user or organization; defaults to PROJECT_SETUP_OWNER_TYPE or auto-detection",
    )


def add_apply_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY"))
    parser.add_argument("--config", default=os.getenv("PROJECT_SETUP_CONFIG", "project_setup.json"))
    add_owner_type_argument(parser)
    add_execution_mode(parser)
    add_bool_pair(parser, "run-labels", "run_labels", "Synchronize labels")
    add_bool_pair(parser, "run-milestones", "run_milestones", "Synchronize milestones")
    add_bool_pair(parser, "run-project-creation", "run_project_creation", "Create Project v2")
    add_bool_pair(parser, "run-issue-generation", "run_issue_generation", "Generate issues and tasks")
    links = parser.add_mutually_exclusive_group()
    links.add_argument("--link-subissues", dest="link_subissues", action="store_true", default=None)
    links.add_argument("--no-link-subissues", dest="link_subissues", action="store_false")
    parser.set_defaults(func=cmd_apply)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="project-setup", description="Set up and automate GitHub repositories")
    subcommands = parser.add_subparsers(dest="command", required=True)

    register_aggregate(subcommands)
    register_cross_repo(subcommands)
    register_guard(subcommands)
    register_queue(subcommands)
    register_knowledge(subcommands)
    register_dependencies(subcommands)
    config = subcommands.add_parser("config", help="Validate or migrate a manifest offline")
    commands = config.add_subparsers(dest="config_command", required=True)
    for name, help_text in (
        ("validate", "Check structure and ownership"),
        ("migrate", "Print upgraded JSON to stdout"),
        ("ownership", "Resolve a source field without contacting GitHub"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--config", default=os.getenv("PROJECT_SETUP_CONFIG", "project_setup.json"))
        if name == "migrate":
            command.add_argument("--aggregate-file", help="Opt in using an explicit aggregate definition")
        if name == "ownership":
            command.add_argument("--repo", required=True)
            command.add_argument("--project-id", required=True)
            command.add_argument("--field-id", required=True)
        command.set_defaults(func=cmd_config)

    init = subcommands.add_parser("init", help="Copy project setup tooling into a target repository")
    init.add_argument("--target", required=True)
    init.add_argument("--source")
    init.add_argument("--profile", choices=sorted(PROFILE_FILES), default="core")
    init.add_argument("--aggregate-file", help="Required for the aggregate profile")
    init.add_argument("--force", action="store_true")
    add_execution_mode(init)
    init.set_defaults(func=cmd_init)

    discover = subcommands.add_parser("discover", help="Inspect a repository and recommend setup options")
    discover.add_argument("--repo")
    discover.add_argument("--config", default=os.getenv("PROJECT_SETUP_CONFIG", "project_setup.json"))
    discover.add_argument("--root", default=".")
    discover.add_argument("--project-type", choices=SUPPORTED_PROJECT_TYPES)
    discover.add_argument("--auto", action="store_true", help="Use configuration defaults without prompts")
    discover.add_argument("--apply", action="store_true", help="Apply the selected setup after review")
    discover.add_argument("--yes", action="store_true", help="Confirm --apply in non-interactive environments")
    discover.set_defaults(func=run_discovery)

    doctor = subcommands.add_parser("doctor", help="Check local project setup prerequisites")
    doctor.add_argument("--config", default=os.getenv("PROJECT_SETUP_CONFIG", "project_setup.json"))
    doctor.set_defaults(func=cmd_doctor)

    labels = subcommands.add_parser("labels")
    labels_sub = labels.add_subparsers(dest="labels_command", required=True)
    labels_sync = labels_sub.add_parser("sync")
    labels_sync.add_argument("--repo")
    labels_sync.add_argument("--file", default="config/project/labels.json")
    add_execution_mode(labels_sync)
    labels_sync.set_defaults(func=cmd_labels_sync)

    milestones = subcommands.add_parser("milestones")
    milestones_sub = milestones.add_subparsers(dest="milestones_command", required=True)
    milestones_sync = milestones_sub.add_parser("sync")
    milestones_sync.add_argument("--repo")
    milestones_sync.add_argument("--file", default="config/project/milestones.json")
    add_execution_mode(milestones_sync)
    milestones_sync.set_defaults(func=cmd_milestones_sync)

    issues = subcommands.add_parser("issues")
    issues_sub = issues.add_subparsers(dest="issues_command", required=True)
    issues_generate = issues_sub.add_parser("generate")
    issues_generate.add_argument("--repo")
    issues_generate.add_argument("--file", default="config/stories/backlog-manifest.json")
    issues_generate.add_argument("--link-subissues", action="store_true")
    add_execution_mode(issues_generate)
    issues_generate.set_defaults(func=cmd_issues_generate)

    project = subcommands.add_parser("project")
    project_sub = project.add_subparsers(dest="project_command", required=True)
    project_create = project_sub.add_parser("create")
    project_create.add_argument("--repo")
    project_create.add_argument("--file", default="config/project/project-definition.json")
    add_owner_type_argument(project_create)
    add_execution_mode(project_create)
    project_create.set_defaults(func=cmd_project_create)
    project_sync = project_sub.add_parser("sync")
    project_sync.add_argument("--repo")
    project_sync.add_argument("--owner")
    project_sync.add_argument("--file", default="config/project/project-definition.json")
    project_sync.add_argument("--project-number", type=int, required=True)
    project_sync.add_argument("--issue-state", choices=("open", "closed", "all"), default="open")
    add_owner_type_argument(project_sync)
    add_execution_mode(project_sync)
    project_sync.set_defaults(func=cmd_project_sync)

    issue_milestones = subcommands.add_parser("issue-milestones")
    issue_milestones_sub = issue_milestones.add_subparsers(dest="issue_milestones_command", required=True)
    issue_milestones_sync = issue_milestones_sub.add_parser("sync")
    issue_milestones_sync.add_argument("--repo")
    issue_milestones_sync.add_argument("--clear-not-planned", action="store_true")
    add_execution_mode(issue_milestones_sync)
    issue_milestones_sync.set_defaults(func=cmd_issue_milestones_sync)

    auto_label = subcommands.add_parser("auto-label")
    auto_label_sub = auto_label.add_subparsers(dest="auto_label_command", required=True)
    auto_label_apply = auto_label_sub.add_parser("apply")
    auto_label_apply.add_argument("--repo")
    auto_label_apply.add_argument("--event-path")
    auto_label_apply.add_argument("--labels-file", default="config/project/labels.json")
    add_execution_mode(auto_label_apply)
    auto_label_apply.set_defaults(func=cmd_auto_label_apply)

    validate_pr = subcommands.add_parser("validate-pr")
    validate_pr.add_argument("--branch")
    validate_pr.add_argument("--base-branch")
    validate_pr.add_argument("--body")
    validate_pr.add_argument("--body-file")
    validate_pr.add_argument("--repo")
    validate_pr.add_argument("--pr-number", type=int)
    validate_pr.add_argument("--comment", action="store_true")
    validate_pr.set_defaults(func=cmd_validate_pr)

    rulesets = subcommands.add_parser("rulesets", help="Plan or reconcile explicitly declared native repository rulesets")
    rulesets_sub = rulesets.add_subparsers(dest="rulesets_command", required=True)
    rulesets_plan = rulesets_sub.add_parser("plan", help="Read and compare rulesets without changes")
    rulesets_plan.add_argument("--repo")
    rulesets_plan.add_argument("--file", default="config/governance/rulesets.json")
    rulesets_plan.set_defaults(func=cmd_rulesets_plan)
    rulesets_apply = rulesets_sub.add_parser("apply", help="Apply a reviewed ruleset plan")
    rulesets_apply.add_argument("--repo")
    rulesets_apply.add_argument("--file", default="config/governance/rulesets.json")
    rulesets_apply.add_argument("--confirm", help="Plan ID printed by `rulesets plan`")
    rulesets_apply.add_argument("--live", action="store_true", help="Authorize the reviewed ruleset changes")
    rulesets_apply.set_defaults(func=cmd_rulesets_apply)

    apply = subcommands.add_parser("apply", help="Apply configured repository setup")
    add_apply_arguments(apply)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        load_env_file()
        args = build_parser().parse_args(argv)
        return int(args.func(args))
    except ValueError as exc:
        raise SystemExit(f"Configuration error: {exc}\nFix the referenced file and run the command again.") from exc
    except OSError as exc:
        raise SystemExit(f"File error: {exc}") from exc
    except GitHubRequestError as exc:
        raise SystemExit(f"GitHub API error: {exc.method} HTTP {exc.status}. Inspect permissions and state.") from None
    except RuntimeError:
        raise SystemExit("Operation stopped. Check access, evidence and current state before retrying.") from None


if __name__ == "__main__":
    raise SystemExit(main())
