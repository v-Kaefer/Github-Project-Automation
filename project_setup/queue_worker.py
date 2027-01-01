"""Deployable single-host signed webhook ingress and aggregate queue worker."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer

from .aggregate import fingerprint
from .aggregate_api import Board
from .github import require_project_client
from .queueing import _scope, process, route_event, tick


MAX_BODY = 2 * 1024 * 1024


@dataclass(frozen=True)
class AutoPolicy:
    """Operator preauthorizes an exact manifest and a bounded no-clear operation set."""
    manifest_sha256: str
    max_writes: int

    def validate(self, config):
        if self.manifest_sha256 != fingerprint(config):
            raise ValueError("Automatic write authorization does not match reviewed manifest")
        if type(self.max_writes) is not int or self.max_writes < 1:
            raise ValueError("Automatic writes require an explicit positive bound")

    def permits(self, preview):
        changes = preview["changes"]
        writes = sum(int(row["target_item"] is None) + len(row["fields"]) for row in changes)
        return (
            not preview["conflicts"] and writes <= self.max_writes
            and all(op["after"] is not None for row in changes for op in row["fields"])
        )


def signed_event(db, config, secret, headers, body):
    """Verify the raw body before interpreting it. Never persist or log it."""
    if not isinstance(secret, bytes) or not secret or len(body) > MAX_BODY:
        return 400, {"status": "invalid"}
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    signature = headers.get("X-Hub-Signature-256", "")
    if not isinstance(signature, str) or not re.fullmatch(r"sha256=[a-f0-9]{64}", signature) or not hmac.compare_digest(signature, expected):
        return 401, {"status": "invalid_signature"}
    event_type = headers.get("X-GitHub-Event")
    delivery = headers.get("X-GitHub-Delivery", "")
    if event_type not in ("issues", "pull_request"):
        return 202, {"status": "skipped"}
    if not isinstance(delivery, str) or not re.fullmatch(r"[0-9a-fA-F-]{1,64}", delivery):
        return 400, {"status": "invalid"}
    try:
        envelope = json.loads(body)
        key = "issue" if event_type == "issues" else "pull_request"
        if not isinstance(envelope, dict) or key not in envelope:
            return 400, {"status": "invalid"}
        result = route_event(db, config, envelope, delivery.lower(), trusted=True)
        return 202, result
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
        return 400, {"status": "invalid"}
    except sqlite3.Error:
        return 503, {"status": "retry"}


def make_handler(db, config, secret):
    class Handler(BaseHTTPRequestHandler):
        # Keep body, URLs, client IP and request metadata out of logs.
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def do_POST(self):
            if self.path != "/github/webhook":
                self.send_error(404)
                return
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                self.send_error(400)
                return
            length = self.headers["Content-Length"]
            if not length.isascii() or not length.isdecimal() or len(length) > 10:
                self.send_error(400)
                return
            size = int(length)
            if not 0 < size <= MAX_BODY:
                self.send_error(413)
                return
            try:
                body = self.rfile.read(size)
            except OSError:
                self.send_error(400)
                return
            if len(body) != size:
                self.send_error(400)
                return
            code, result = signed_event(db, config, secret, self.headers, body)
            response = json.dumps(result).encode("ascii")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    return Handler


def run_once(db, config, client_factory, *, policy=None, interval=86400, now=None, retry_base=60):
    if policy is not None:
        policy.validate(config)
    tick(db, config, interval=interval, now=now)
    return process(db, config, client_factory, automated=True, policy=policy, now=now, retry_base=retry_base)


def register_serve(parser):
    parser.add_argument("--repo", required=True)
    parser.add_argument("--port", type=int, default=8765, help="Loopback HTTP ingress behind a trusted TLS reverse proxy")
    parser.add_argument("--interval", type=int, default=86400, help="Full-scan interval, seconds")
    parser.add_argument("--poll", type=int, default=10, help="Queue polling interval, seconds")
    parser.add_argument("--retry-base", type=int, default=60)
    parser.add_argument("--authorize-config-sha256", help="Explicit SHA256 of reviewed manifest (otherwise report only)")
    parser.add_argument("--max-writes", type=int, help="Bound per automated plan, required when authorizing writes")


def service_board(repo, config, policy):
    client = require_project_client(repo, aggregate_config=config)
    if policy is not None and client.source != "github-app":
        raise ValueError("Unattended automatic writes require a scoped GitHub App credential")
    return Board(client)


def serve(args, config):
    if not 0 < args.port <= 65535 or min(args.interval, args.poll, args.retry_base) < 1:
        raise ValueError("Invalid service settings")
    _, repositories = _scope(config)
    if args.repo.lower() not in repositories:
        raise ValueError("Repository outside authority")
    if bool(args.authorize_config_sha256) != (args.max_writes is not None):
        raise ValueError("Specify manifest fingerprint and write bound together")
    policy = AutoPolicy(args.authorize_config_sha256, args.max_writes) if args.authorize_config_sha256 else None
    if policy is not None:
        policy.validate(config)
    secret = os.environ.get("GPA_WEBHOOK_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise ValueError("GPA_WEBHOOK_SECRET must be a strong secret (minimum 32 bytes)")
    # Recreate authenticated clients periodically, never persist credentials.
    board = None
    expires = 0

    def client_factory():
        nonlocal board, expires
        if board is None or time.monotonic() >= expires:
            board = service_board(args.repo, config, policy)
            expires = time.monotonic() + 2400
        return board

    server = HTTPServer(("127.0.0.1", args.port), make_handler(args.db, config, secret))
    ingress = threading.Thread(target=server.serve_forever, daemon=True)
    ingress.start()
    try:
        while True:
            try:
                result = run_once(args.db, config, client_factory, policy=policy,
                                  interval=args.interval, retry_base=args.retry_base)
                if result["status"] != "idle":
                    print(json.dumps(result, sort_keys=True), flush=True)
                if result["status"] == "failed":
                    board = None
            except (sqlite3.Error, ValueError, OSError):
                print('{"status":"retry","reason":"Queue unavailable"}', flush=True)
            if not ingress.is_alive():
                raise RuntimeError("Webhook ingress unavailable")
            time.sleep(args.poll)
    except KeyboardInterrupt:
        return 0
    finally:
        if ingress.is_alive():
            server.shutdown()
        server.server_close()
        ingress.join(timeout=5)
