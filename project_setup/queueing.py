"""Single-host SQLite queue for trusted Project refresh hints."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import re
import sqlite3
import time

from .aggregate import fingerprint, reconcile
from .aggregate_api import Board
from .cross_repo import canonical_repo
from .github import require_project_client
from .manifest import load_manifest, read_object, validate_manifest


def _scope(config):
    validate_manifest(config)
    if config.get("profile") != "aggregate":
        raise ValueError("Queue requires an aggregate profile")
    spec = config["aggregate"]
    return spec["destination"]["nodeId"], {
        canonical_repo(repo) for source in spec["sources"] for repo in source["repositories"]
    }


@contextmanager
def _transaction(db):
    if str(db) in ("", ":memory:"):
        raise ValueError("Queue requires a persistent local database")
    with closing(sqlite3.connect(db, timeout=30)) as conn, conn:
        # Retain the write lock even during remote reads. A crash rolls back the
        # dequeue. Every subsequent attempt starts from the current Project state.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, target TEXT NOT NULL, repo TEXT NOT NULL,
            content TEXT NOT NULL, attempts INTEGER DEFAULT 0, notifications INTEGER DEFAULT 1,
            UNIQUE(target, repo, content))""")
        if "ready_at" not in {column[1] for column in conn.execute("PRAGMA table_info(jobs)")}:
            conn.execute("ALTER TABLE jobs ADD COLUMN ready_at INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE TABLE IF NOT EXISTS deliveries (digest TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE IF NOT EXISTS ticks (target TEXT PRIMARY KEY, last_run INTEGER NOT NULL)")
        yield conn


def _put(conn, target, repo, content):
    inserted = conn.execute("INSERT OR IGNORE INTO jobs(target,repo,content) VALUES (?,?,?)",
                            (target, repo, content)).rowcount
    if not inserted:
        conn.execute("UPDATE jobs SET notifications=notifications+1 WHERE target=? AND repo=? AND content=?",
                     (target, repo, content))
    return {"status": "queued" if inserted else "coalesced"}


def enqueue(db, config, repo, content, delivery, *, trusted=False, fork=False):
    """Trust and fork state must come from a verified envelope, never a PR body."""
    if trusted is not True or fork is not False:
        return {"status": "skipped"}
    target, allowed = _scope(config)
    if canonical_repo(repo) not in allowed:
        return {"status": "skipped"}
    if (not isinstance(content, str) or not re.fullmatch(r"[A-Za-z0-9_+/=-]{1,256}", content)
            or not isinstance(delivery, str) or not delivery.strip() or len(delivery) > 512):
        raise ValueError("Invalid notification identifiers")
    repo = canonical_repo(repo)
    digest = fingerprint([target, repo, content, delivery])
    with _transaction(db) as conn:
        if not conn.execute("INSERT OR IGNORE INTO deliveries VALUES (?)", (digest,)).rowcount:
            return {"status": "duplicate"}
        return _put(conn, target, repo, content)


def route_event(db, config, envelope, delivery, *, trusted=False):
    """Accept only a verified producer's issue or same-repository PR hint."""
    skipped = {"status": "skipped"}
    if trusted is not True or not isinstance(envelope, dict):
        return skipped
    repository = envelope.get("repository")
    if not isinstance(repository, dict) or repository.get("fork") is not False:
        return skipped
    repo = canonical_repo(repository.get("full_name"))
    if ("issue" in envelope) == ("pull_request" in envelope):
        return skipped
    content = envelope.get("issue", envelope.get("pull_request"))
    if not isinstance(content, dict):
        return skipped
    if "pull_request" in envelope:
        for side in ("base", "head"):
            branch = content.get(side)
            owner = branch.get("repo") if isinstance(branch, dict) else None
            if not isinstance(owner, dict) or str(owner.get("full_name")).lower() != repo:
                return skipped
    elif "pull_request" in content or content.get("repository_url", "").lower() != f"https://api.github.com/repos/{repo}":
        return skipped
    return enqueue(db, config, repo, content.get("node_id"), delivery, trusted=True)


def tick(db, config, *, interval=3600, now=None):
    """Called by a local scheduler. A pending full scan absorbs later ticks."""
    target, _ = _scope(config)
    if type(interval) is not int or interval < 1:
        raise ValueError("Use a positive tick interval in seconds")
    now = int(time.time() if now is None else now)
    with _transaction(db) as conn:
        last = conn.execute("SELECT last_run FROM ticks WHERE target=?", (target,)).fetchone()
        if last and now < last[0] + interval:
            return {"status": "skipped"}
        conn.execute("INSERT OR REPLACE INTO ticks VALUES (?,?)", (target, now))
        return _put(conn, target, "", "")


class _ScopedStore:
    """Reject a forged or transferred content ID even between plan and write."""

    def __init__(self, store, repo):
        self.store = store
        self.repo = repo
        self.metrics = store.metrics

    def verify(self, spec):
        self.store.verify(spec)

    def items(self, project, content):
        rows = self.store.items(project, content)
        if self.repo and any(canonical_repo(row["repo"]) != self.repo for row in rows.values()):
            raise RuntimeError("Notification repository mismatch")
        return rows

    def add(self, *args):
        return self.store.add(*args)

    def assign(self, *args):
        return self.store.assign(*args)


def _metrics(after, before):
    # Never expose values, raw API responses, arbitrary metric names or event bodies.
    metrics = {}
    for key in ("reads", "writes", "retries", "rate_remaining", "rate_reset"):
        value = after.get(key)
        if type(value) is int:
            metrics[key] = value if key.startswith("rate_") else value - before.get(key, 0)
    return metrics


def _summary(result, before):
    return {
        "plan_id": result["plan_id"], "changes": len(result["changes"]),
        "fields": sum(len(change["fields"]) for change in result["changes"]),
        "conflicts": len(result["conflicts"]), "skipped": result["skipped"],
        "writes": result["writes"], "duration_ms": result["duration_ms"], "api": _metrics(result["api"], before),
        "memberships": sum(change["target_item"] is None for change in result["changes"]),
        "clears": sum(op["after"] is None for change in result["changes"] for op in change["fields"]),
    }


def process(db, config, store, *, live=False, confirm=None, automated=False, policy=None, now=None, retry_base=60):
    """Review or apply one job. Only successful confirmed jobs leave the queue."""
    target, allowed = _scope(config)
    if type(live) is not bool or live != (confirm is not None) or (live and not confirm):
        raise ValueError("Use --live with a reviewed plan ID")
    if automated:
        if live or confirm is not None:
            raise ValueError("Automated processing requires separate policy, not manual confirmation")
        if policy is not None:
            policy.validate(config)
        if type(retry_base) is not int or retry_base < 1:
            raise ValueError("Invalid retry interval")
    now = int(time.time() if now is None else now)
    with _transaction(db) as conn:
        job = conn.execute("""SELECT id,repo,content,attempts,notifications FROM jobs
                              WHERE target=? AND (?=0 OR ready_at<=?)
                              ORDER BY CASE WHEN ? THEN ready_at ELSE 0 END, id LIMIT 1""",
                           (target, int(automated), now, int(automated))).fetchone()
        if not job:
            pending = conn.execute("SELECT count(*) FROM jobs WHERE target=?", (target,)).fetchone()[0]
            return {"status": "idle", "pending": pending}
        key, repo, content, attempts, notifications = job
        if not (repo or content):
            kind = "full"
        elif repo in allowed and content:
            kind = "targeted"
        else:
            kind = "revoked"
        if automated and callable(store):
            try:
                store = store()
            except (RuntimeError, ValueError, OSError, SystemExit, ImportError):
                conn.execute("UPDATE jobs SET attempts=attempts+1, ready_at=? WHERE id=?",
                             (now + min(3600, retry_base * 2 ** min(attempts, 6)), key))
                return {"status": "failed", "reason": "Authentication or client unavailable", "job": key,
                        "attempts": attempts + 1, "dry_run": True}
        before = dict(store.metrics)
        start = time.monotonic()
        application_started = live
        try:
            if kind == "revoked":
                raise ValueError("Revoked authority")
            scoped = _ScopedStore(store, repo)
            result = reconcile(config, scoped, content=content or None, confirm=confirm)
            status = "conflict" if result["conflicts"] else ("applied" if live else "planned")
            if automated and policy is not None and status == "planned":
                if policy.permits(result):
                    # Mark before confirmation: a later failure may follow a remote mutation.
                    application_started = True
                    result = reconcile(config, scoped, content=content or None, confirm=result["plan_id"])
                    status = "applied"
                else:
                    status = "blocked"
            report = {"status": status, **_summary(result, before)}
        except (RuntimeError, ValueError, OSError, KeyError, TypeError):
            report = {"status": "failed", "reason": "Review current permissions, state and plan ID",
                      "api": _metrics(store.metrics, before),
                      "duration_ms": round((time.monotonic() - start) * 1000, 2)}
        if report["status"] == "applied":
            conn.execute("DELETE FROM jobs WHERE id=?", (key,))
        elif report["status"] in ("failed", "conflict"):
            # A revoked route or partial failure must not starve other work.
            conn.execute("DELETE FROM jobs WHERE id=?", (key,))
            attempts += 1
            conn.execute("INSERT INTO jobs(target,repo,content,attempts,notifications) VALUES (?,?,?,?,?)",
                         (target, repo, content, attempts, notifications))
        if automated and report["status"] != "applied":
            # Failed/conflicting rows have been rotated; update by unique identity, not old ID.
            delay = min(3600, retry_base * 2 ** min(attempts, 6)) if report["status"] in ("failed", "conflict") else retry_base
            conn.execute("UPDATE jobs SET ready_at=? WHERE target=? AND repo=? AND content=?",
                         (now + delay, target, repo, content))
        pending = conn.execute("SELECT count(*) FROM jobs WHERE target=?", (target,)).fetchone()[0]
        return {**report, "kind": kind, "job": key, "attempts": attempts, "notifications": notifications,
                "pending": pending, "dry_run": not application_started}


def _command(args):
    try:
        config = load_manifest(args.config)
        if args.operation == "event":
            result = route_event(args.db, config, read_object(args.event_path), args.delivery, trusted=args.trusted)
        elif args.operation == "enqueue":
            result = enqueue(args.db, config, args.repo, args.content, args.delivery,
                             trusted=args.trusted, fork=args.fork)
        elif args.operation == "tick":
            result = tick(args.db, config, interval=args.interval)
        elif args.operation == "serve":
            from .queue_worker import serve
            return serve(args, config)
        else:
            if (canonical_repo(args.repo) not in _scope(config)[1]
                    or args.live != (args.confirm is not None) or args.confirm == ""):
                raise ValueError("Invalid queue execution mode or repository")
            store = Board(require_project_client(args.repo, aggregate_config=config))
            result = process(args.db, config, store, live=args.live, confirm=args.confirm)
    except (sqlite3.Error, OSError, RuntimeError, ValueError, SystemExit):
        raise SystemExit("Queue request failed. Check the trusted manifest, database and authentication.") from None
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] in ("failed", "conflict"))


def register_queue(subcommands):
    queue = subcommands.add_parser("queue", help="Serialize aggregate refreshes on one trusted host")
    commands = queue.add_subparsers(dest="operation", required=True)
    for name in ("enqueue", "event", "tick", "process", "serve"):
        parser = commands.add_parser(name)
        parser.add_argument("--db", required=True)
        parser.add_argument("--config", default="project_setup.json")
        if name == "serve":
            from .queue_worker import register_serve
            register_serve(parser)
            continue
        if name == "event":
            parser.add_argument("--event-path", required=True)
            parser.add_argument("--delivery", required=True)
            parser.add_argument("--trusted", action="store_true")
            continue
        if name == "tick":
            parser.add_argument("--interval", type=int, default=3600)
            continue
        parser.add_argument("--repo", required=True)
        if name == "enqueue":
            parser.add_argument("--content", required=True)
            parser.add_argument("--delivery", required=True)
            parser.add_argument("--trusted", action="store_true")
            parser.add_argument("--fork", action="store_true")
        else:
            mode = parser.add_mutually_exclusive_group()
            mode.add_argument("--live", action="store_true")
            mode.add_argument("--dry-run", action="store_true")
            parser.add_argument("--confirm")
    queue.set_defaults(func=_command)
