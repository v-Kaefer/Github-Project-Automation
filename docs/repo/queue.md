# Aggregate refresh queue (GPA-09)

Use one persistent local SQLite file per aggregate on **one trusted host**. All producers and workers must share this file. Restrict its directory to the service account. Keep it outside checkouts and caches. Separate ephemeral runners, distributed locks and network drives are unsupported. Direct aggregate commands bypass this serialization, so pause other writers before enabling it.

## Event boundary

A notification identifies content to re-read. Never pass PR code, body text, field values or credentials. The producer checks event provenance and the repository and fork identities against trusted GitHub data. The manifest must come from a trusted checkout. Skip events when trust or fork status is unknown.

```python
from project_setup.queueing import enqueue, tick, process

result = enqueue(db, config, repo, content_node_id, delivery_id,
                 trusted=verified, fork=is_fork)
```

For verified Issues and Pull Request envelopes use
`project-setup queue event --event-path event.json --delivery DELIVERY --config sandbox.json --db state/aggregate.db --trusted`.
Only a trusted producer may assert provenance after verifying delivery. The router discards bodies
and rejects forks or unverifiable base/head repositories. Use `enqueue` for already resolved content IDs.

The return status is `skipped`, `duplicate`, `coalesced` or `queued`. The delivery ID must be stable across retries. Its digest includes the destination, normalized repository and content ID. Distinct notifications for the same pending item share a job. Delayed notifications re-read current authority. The worker rejects content that moved to another repository. Deduplication digests persist for the life of the database. Monitor disk usage.

## Example with an authorized synthetic sandbox

Supply an aggregate profile and an installation with visibility into every declared source and permission to read the Projects. A live worker needs destination Project write access. The `--trusted` flag is the operator's assertion after verification. Never build it from a webhook field.

```sh
project-setup queue enqueue --config sandbox.json --db state/aggregate.db --repo example/web --content I_NODE --delivery delivery-42 --trusted
project-setup queue tick --config sandbox.json --db state/aggregate.db --interval 3600
project-setup queue process --config sandbox.json --db state/aggregate.db --repo example/web --dry-run
```

Invoke `tick` regularly with a host scheduler. The first invocation enqueues a full scan. The interval in seconds controls subsequent scans and pending scans coalesce. No background service is installed.

Each process invocation handles one job. Review the returned `plan_id`, changes, memberships, field and clear counts, conflicts, API counters, duration, pending depth and retry attempts. To inspect the corresponding redacted field diff, run `project-setup aggregate --config sandbox.json --repo example/web --content I_NODE --dry-run` using the producer's content ID. Omit `--content` for a full scan. Verify that both plan IDs match before authorizing writes. The queue never prints raw API errors or field values.

```sh
project-setup queue process --config sandbox.json --db state/aggregate.db --repo example/web --live --confirm REVIEWED_PLAN_ID
```

Dry runs keep the job pending. Only a successful confirmed run removes it, including a confirmed zero-change plan. Failed or conflicting jobs move to the back for a fresh review and return a nonzero CLI exit. A failed live run may have applied some changes. Inspect the current Projects before confirming a new plan. Never blindly repeat a failed write.

## Recovery and rollback

SQLite holds a write transaction throughout processing. A competing process waits up to 30 seconds for the lock. Retry lock failures with the same delivery ID. A crash rolls back the local dequeue. Remote updates are separate, so the next review recomputes the remaining changes. A revoked repository remains pending and cannot write. Stop producers and workers before backing up the database or reverting the worker. Preserve the queue and review any remote rollback manually against the source and destination history.
