# PR lifecycle v1

Set `prAutomation.sync.lifecycleVersion` to integer `1` in a schemaVersion 1 manifest.
Omit it to restore legacy behavior. Keep `projectStatus` mapped to real Project
options for `draft`, `review`, `closed` (cancelled without merge) and `merged`.

Run `python -m project_setup.pr_sync_router --repo OWNER/REPO --event-path event.json --config project_setup.json --dry-run`.
This requires read access to pull requests, issues and any configured Project.
Live writes require Issues and Pull requests write access and Project write access
for managed Status. The aggregate profile disables direct Project writes.

The event identifies a single PR. GPA reads its current state, verifies both
repositories and follows one local `Closes #123`, `Fixes #123` or `Resolves #123`.
For task Status, all pages of repository PR history are scanned. Review takes
priority over draft, then merged, then cancelled. A PR keeps its own status.
A stale event cannot turn a merged PR back into a draft. Concurrent edits
during pagination can require another reconciliation. The read-only
`task_phase(client, repo, task_number, promotion_paths=paths)` returns these
keys or `None` without a match. Only `merged` signals completion.

Promotions follow `promotionPaths` and accept local `#123` entries under
`## Related PRs`. Each promotion has its own backlink on each related PR.
Cancellation leaves metadata untouched. Otherwise GPA adds missing assignees,
seeds empty label families and empty milestones, and preserves existing
selections. Removing an inherited value can cause it to be seeded again.
Use the corresponding sync switches to opt out. Status and generated comments
are managed by GPA. Disable sync before restoring saved manual values.
