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

## Persistent service (opt-in)

On a single trusted host, run the queue as a foreground service supervised by
your OS service manager, with a private, persistent state directory and protected
manifest. Configure the App installation to permit the declared sources and
destination; do not reuse the administrative App. Set a high-entropy
`GPA_WEBHOOK_SECRET` (minimum 32 bytes) via the service manager's secure
environment. Configure the GitHub App webhook URL over HTTPS at a trusted TLS
reverse proxy forwarding only POST `/github/webhook` to loopback port 8765.
Subscribe to Issues and Pull requests only. The service checks the exact raw
request body with HMAC-SHA256 and rejects invalid signatures; unsupported events
and forks are skipped. It stores no event body. Configure ingress rate and request
size limits (the service accepts at most 2 MiB) and monitor failed deliveries;
redelivery may be necessary. Periodic full scans recover missed hints.

Report-only mode is the default:

```sh
project-setup queue serve --config trusted.json --db /protected/state/aggregate.db --repo example/web
```

This starts a local HTTP ingress and one serialized worker, schedules a full
scan every 86400 seconds, and processes pending jobs (poll every 10 seconds).
Override with `--interval`, `--poll`, `--retry-base`, or `--port`. Dry runs stay
pending and receive a cooldown instead of blocking later jobs. Failure/conflict
retries use persistent exponential backoff capped at one hour. A client is
refreshed periodically or after a failure. Do not run separate direct writers
while the service is active. Stop the service before changing its manifest or
backing up its database.

After reviewing the manifest and preview in a disposable sandbox, calculate
the exact configuration fingerprint offline:

```sh
python -c "from project_setup.aggregate import fingerprint; from project_setup.manifest import load_manifest; print(fingerprint(load_manifest('trusted.json')))"
```

An operator may explicitly enable bounded automatic writes for that exact
manifest (replace the example bound with the reviewed maximum):

```sh
project-setup queue serve --config trusted.json --db /protected/state/aggregate.db --repo example/web --authorize-config-sha256 REVIEWED_SHA256 --max-writes 50
```

Each event is only a hint. The worker generates a fresh plan under the queue's
serialization lock and checks authority, conflicts, logical membership/field
write count and absence of clears. It re-plans against the same plan ID before
applying. Any different or over-limit plan fails closed or is blocked; automatic
clears are never authorized (use separately reviewed manual commands). After a
partial failure, only the remaining current delta can be planned; review
remote data before manually resuming. Automatic authority is bound to the
loaded manifest snapshot; stop/restart and re-review if changing it.
Normal successful zero-change jobs are removed without mutations. Reports
never include event payloads or field values. Do not treat this deployment
recipe as live QA approval: a real App, TLS ingress, host supervisor, and
isolated multi-repo sandbox must be configured and validated separately.

Automatic unattended writes require a verified scoped GitHub App token; a legacy PAT is not accepted for the automatic service. Manual dry-run and confirmed CLI operations retain their existing authentication rules.
