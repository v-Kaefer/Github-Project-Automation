# PR Sync

## Status

**Implemented.**

PR Sync is GPA's post-Guardrails synchronization lane. The public workflow is `.github/workflows/pr-sync.yml`; `project_setup.pr_sync_router` selects one of two modes:

```text
Implementation PR -> project_setup.pr_sync + PR Project membership
Promotion PR      -> project_setup.promotion_sync
```

After successful Guardrails, the router resolves the live PR once per `workflow_run`.
Routing and synchronization use that same snapshot. The router skips forks and
events without a verifiable head repository before Project discovery.

`prAutomation.sync.enabled: false` disables implementation and promotion sync,
including PR membership and backlinks. `syncProject: false` disables only Project
discovery and updates. Autofill and Guardrails run separately. A dry-run may
read GitHub and reports proposed changes without applying them.

## Architecture

```mermaid
flowchart TD
    I[Issue / task] --> LB[Optional GPA Linked Branch creation]
    LB --> DEV[GitHub native Development relationship]
    DEV --> IP[Implementation PR]
    I --> AF[Autofill]
    IP --> AF
    AF --> G[Guardrails on live PR]
    G -->|success| W[workflow_run]
    W --> R[PR Sync Router]

    R -->|Implementation| IS[Implementation Sync]
    IS --> META[Labels / milestone / assignees]
    IS --> TASK[Task -> Project v2]
    IS --> IPR[Implementation PR -> Project v2]

    R -->|Promotion| PS[Promotion Sync]
    PS --> AGG[Aggregate Related PR metadata]
    AGG --> PPR[Promotion PR native metadata]
    PS --> PPROJ[Promotion PR -> Project v2]
    PS --> BACK[Stage-specific backlinks]
```

Lifecycle events that need a direct transition also enter the router: `ready_for_review`, `converted_to_draft`, and `closed`.

## Implementation Sync

Implementation PRs identify one canonical linked issue/task with `Closes #123`, `Fixes #123`, or `Resolves #123`. The task drives configured PR label families, milestone, assignees, parent/sub-issue linkage, and task Project v2 membership/status.

When Project v2 is enabled, **both the linked task and the implementation PR itself are Project items**. This makes the PR's native `Projects` sidebar reflect the same review lifecycle instead of only tracking the task.

Default lifecycle:

| PR state | Project status |
| --- | --- |
| Draft | `In progress` |
| Open / review | `In review` |
| Closed without merge | `In progress` |
| Merged | `Done` |

## Native Development relationship on non-default branches

GitHub interprets closing keywords as native issue links only when the PR targets the repository default branch. GPA's normal implementation lane targets `develop`, so `Closes #123` remains the canonical GPA metadata reference but cannot by itself populate GitHub's `Development` sidebar.

For native Development linkage, create the implementation branch as a GitHub **Linked Branch** before opening the PR:

```bash
python -m project_setup.linked_branch \
  --repo owner/repository \
  --issue 123 \
  --branch feat/issue-123-example \
  --base develop \
  --live
```

The branch name is caller-controlled. Live QA showed that GitHub does not always propagate a Linked Branch to the Development PR relationship when the PR targets a non-default base. After opening the PR, explicitly preview and link it:

```bash
python -m project_setup.linked_branch --repo owner/repository --issue 123 \
  --branch feat/issue-123-example --base develop --link-pr 456 --dry-run
python -m project_setup.linked_branch --repo owner/repository --issue 123 \
  --branch feat/issue-123-example --base develop --link-pr 456 --live
```

The live command verifies the open issue, exact same-repository head and base, and the native Linked Branch before adding a manual closing reference. An existing native relationship is a no-op; unrelated existing references or foreign PRs are refused. A linked PR can close its issue on merge to the default branch, so use only after reviewing the intended association. An ordinary branch cannot be retroactively converted to a native Linked Branch by this helper.

## Promotion Sync

Promotion paths are not skipped. Committed paths are:

```text
develop -> Q.A
Q.A -> main
```

Promotion Sync reads the validated `## Related PRs` manifest and never selects a first issue as a fake canonical task. It:

1. aggregates GitHub-native metadata from all constituent PRs;
2. applies consensus labels/milestone and unioned assignees to the promotion PR;
3. adds/updates the promotion PR itself in Project v2;
4. maintains stage-specific backlinks on constituent PRs.

Each managed label family (`type:`, `priority:`, `test:` by default) requires
unanimous agreement, independently of the other families. A missing or
conflicting value leaves the current family or milestone intact. Incomplete
target data also blocks replacement of that field. The summary records conflicts.
Assignees are a deduplicated union.

## Project v2 resolution

Project operations require `PROJECT_SETUP_PAT`. GPA resolves the target board in this order:

1. explicit `--project-number`;
2. `PROJECT_SETUP_PROJECT_NUMBER`;
3. if a Project PAT exists, exact unique title match using the `name` in `projectDefinitionFile`.

If title discovery finds zero projects, GPA skips Project mutation with an explicit diagnostic. If multiple Projects share the configured title, GPA fails rather than choosing one arbitrarily. This makes `PROJECT_SETUP_PROJECT_NUMBER` optional when the configured board already exists with a unique name.

Repository-scoped labels, milestone, assignees, Related PRs, and backlinks continue to work when Project configuration is absent.

## Related PR Detection

`project_setup.related_prs` owns promotion discovery, Autofill, and validation. It unions and deduplicates merged PRs whose head branches match configured regexes, explicit body references, and references inherited from earlier promotions.

Default branch-pattern examples are intentionally broad and fully replaceable:

```text
^feat/
^fix/
^docs/
^refactor/
^test/
^hotfix/
^phase/
^task/
^chore/
^ci/
^release/
```

## Configuration

```json
{
  "prAutomation": {
    "relatedPrs": {
      "enabled": true,
      "branchPatterns": [
        "^feat/", "^fix/", "^docs/", "^refactor/", "^test/",
        "^hotfix/", "^phase/", "^task/", "^chore/", "^ci/", "^release/"
      ],
      "bodySections": ["Related PRs", "Related Pull Requests"],
      "includeBranchMatches": true,
      "includeBodyReferences": true,
      "inheritBodyReferences": true,
      "fallbackDays": 7
    },
    "sync": {
      "enabled": true,
      "syncLabels": true,
      "labelPrefixes": ["type:", "priority:", "test:"],
      "syncMilestone": true,
      "syncAssignees": true,
      "assignAuthorWhenTaskUnassigned": true,
      "linkSubissues": true,
      "syncProject": true,
      "promotionPaths": [
        {"head": "develop", "base": "Q.A"},
        {"head": "Q.A", "base": "main"}
      ],
      "projectStatusField": "Status",
      "projectStatus": {
        "draft": "In progress",
        "review": "In review",
        "closed": "In progress",
        "merged": "Done"
      }
    }
  }
}
```

## Authentication and security

Repository-scoped synchronization uses `${{ github.token }}`. `PROJECT_SETUP_PAT` is reserved for Projects v2 and for explicit local/live operations that require user-scoped GitHub capabilities such as creating Linked Branches.

Privileged Actions continue to run trusted base/default-branch code; untrusted PR head code is never executed with write credentials.

## Live validation

The protected `Q.A -> main` lane now verifies:

1. disposable GitHub resource lifecycle;
2. implementation metadata on a non-default base;
3. **linked task and implementation PR** Project v2 membership/status;
4. promotion PR native metadata and Project lifecycle;
5. a real Linked Branch becoming a native Development-linked PR against a non-default base;
6. complete cleanup.

A sticky comment alone is never sufficient evidence: the tests re-read the native GitHub objects/Project state.

See `pr-governance-architecture.md` for the overall governance model.
