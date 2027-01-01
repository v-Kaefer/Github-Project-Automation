# Q.A Validation Policy

## Promotion flow

The release flow is intentionally linear:

```text
implementation branch -> develop -> Q.A -> main
```

- implementation branches are integrated into `develop`;
- only `develop` may open a promotion PR to `Q.A`;
- only `Q.A` may open a promotion PR to `main`;
- `main` should not receive direct feature or hotfix promotion while this policy is enabled.

The source restrictions are enforced by:

- `.github/workflows/qa-source-branch.yml`;
- `.github/workflows/main-source-branch.yml`;
- `project_setup.pr_validation.validate_branch`.

## Q.A gate 1: deterministic validation

`.github/workflows/qa-validation.yml` runs on pull requests and pushes targeting `Q.A`.

It validates:

- the complete `make check` suite on Ubuntu / Python 3.11;
- Python 3.11, 3.12, 3.13, and 3.14 on Ubuntu;
- Python 3.11 and 3.14 on Windows;
- Python 3.11 and 3.14 on macOS;
- installation of GNU Make on the Windows runner;
- package installation and `pip check`;
- all documented CLI entrypoints;
- Q.A black-box installer and dry-run tests;
- Makefile `.env` resolution and command-line override behavior;
- `make doctor` in read-only mode;
- wheel and source-distribution builds;
- installation of the built wheel in a clean virtual environment.

This workflow must not require GitHub write credentials. The final `qa-gate` job aggregates repository quality, the full compatibility matrix, and package-artifact validation into one stable branch-protection check.

## Q.A gate 2: live sandbox validation

`pr-metadata.yml` calls `qa-live.yml` only after successful PR validation on a
same-repository `Q.A -> main` pull request. A push to `Q.A` runs deterministic
validation. Live Q.A has no standalone dispatch.

The live workflow checks the PR number, source repository and branch pair,
then verifies that the checkout of `refs/heads/Q.A` matches the event's head
SHA before running any candidate code. A stale run fails. Review the exact
commit before approving access to the `qa` environment. Restrict writes to
`Q.A` to trusted maintainers. SHA equality alone does not establish trust.

The caller grants read access to contents. The reusable job takes its credential
from the [job environment](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows).

Configure the Environment with:

| Type | Name | Value |
| --- | --- | --- |
| Environment variable | `QA_REPOSITORY` | Dedicated disposable repository in `owner/repository` format |
| Environment secret | `QA_PROJECT_SETUP_PAT` | PAT with the repository and Project v2 permissions required by the current implementation |

The workflow maps `QA_PROJECT_SETUP_PAT` to `PROJECT_SETUP_PAT` only inside the live test job. Secret values are never printed.

The source repository must never be used as `QA_REPOSITORY`; the workflow and test script reject that configuration.

For stronger isolation, use a dedicated Q.A/bot GitHub account that owns or only has access to the sandbox repository and its temporary Projects. Avoid using a developer's broad personal token for automated Q.A. If the `qa` Environment uses required reviewers, the live credential is not released until the environment gate is approved.

### Live resources tested

The five steps cover label, milestone and Project provisioning, structured
PR metadata, implementation PR membership, promotion metadata and lifecycle,
and native Development linkage. They create disposable branches, commits,
issues and PRs, including a promotion merge inside the sandbox. Closed issues
and PRs remain in its history. Temporary branches, labels, milestones and
Projects are cleaned up. Check both `qa-live-gate` and the caller's separate
deployment cleanup job. After cancellation, inspect the sandbox for leftovers.

## Manual issue-generation test

Issue generation is not idempotent yet and GitHub issues are not normally deletable. It is therefore excluded from the automatic Q.A gate.

`.github/workflows/qa-issue-generation.yml` is manual-only and requires the exact confirmation:

```text
RUN_NON_IDEMPOTENT_TEST
```

It creates a uniquely named story and task in the dedicated sandbox, verifies the parent reference, closes both as `not_planned`, and restores any labels it temporarily changed or created.

The two closed Q.A issues remain visible in sandbox history by design.

## Recommended required checks

For PRs into `Q.A`, require:

- `validate-qa-source`;
- `qa-gate`.

This keeps branch protection stable even when the compatibility matrix changes.

After the `qa` Environment is configured and stable, require `qa-live-gate` as evidence before promotion from `Q.A` to `main`.

For PRs into `main`, require:

- `validate-main-source`;
- the normal repository/PR metadata checks;
- evidence that the exact Q.A commit passed `qa-gate` and `qa-live-gate`.

## Failure policy

A Q.A failure blocks promotion. Fixes return to an implementation branch or `develop`; do not patch `Q.A` directly unless the repository policy is explicitly changed.
