# Issue closure and Development review

Each invocation reads one issue from a trusted repository. Preview from a trusted checkout with access to Issues and Pull requests. Use `--config PATH` to select a manifest with custom `prAutomation.sync.promotionPaths`. The default is `project_setup.json`.

```sh
python -m project_setup guard check --repo example/api --issue 7 --policy code --pr 9 --dry-run
python -m project_setup guard check --repo example/api --issue 7 --policy non-code --dry-run
python -m project_setup guard backfill --repo example/api --issue 7 --pr 9 --allow-body-append --dry-run
```

Review the action and reason. In an authorized sandbox only, replace `--dry-run` with `--live --confirm PLAN_ID` using that preview's `plan_id`. Changed inputs invalidate approval. Grant Issues write for state changes or Pull requests write for PR edits. Keep credentials away from PR code.

- The default check policy is report only. The `gpa:manual` issue label blocks all changes.
- Code requires a local implementation PR with one unambiguous task reference. A verified merge closes an open issue without a prior reason when no implementation is active. A verified open implementation can reopen a completed issue. Explicitly reopened, duplicate and not planned decisions are preserved. Forks and promotion PRs cannot authorize a change.
- Non-code completion requires both `gpa:non-code` and `gpa:done` labels and a reasonless open issue. The former excludes code transitions.
- Backfill reads [native Development links](https://docs.github.com/en/graphql/reference/pulls#pullrequest) including manual links. Existing links, competing references, foreign repositories and unsupported cases are report only. With explicit authorization it appends a closing keyword to an open local PR targeting the default branch. [GitHub linking rules](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue) mean a merge can close the issue. Review this consequence before authorizing.

Incomplete reads abort. Writes use fresh snapshots and readback. There is no atomic lock across GitHub requests. Avoid concurrent editors. On an uncertain result, inspect both the body and Development before running a new preview. To roll back, review current history and reverse only the approved state change or remove only the appended line. Preserve subsequent human edits.
