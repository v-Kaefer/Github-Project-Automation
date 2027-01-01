from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable, TypeVar
from http.client import IncompleteRead
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta


API_BASE = "https://api.github.com"
GRAPHQL_URL = f"{API_BASE}/graphql"
API_VERSION = "2022-11-28"
RETRYABLE_HTTP_STATUS = {429, 502, 503, 504}
IDEMPOTENT_METHODS = {"GET", "HEAD"}
HTTP_TIMEOUT_SECONDS = 30
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class GitHubRequestError(RuntimeError):
    def __init__(self, method: str, url: str, status: int, details: str):
        super().__init__(f"GitHub API request failed ({method} {url}) status={status}: {details}")
        self.method = method
        self.url = url
        self.status = status
        self.details = details


@dataclass(frozen=True)
class GhAuthStatus:
    installed: bool
    authenticated: bool
    detail: str


def load_env_file(path: str | os.PathLike[str] | None = None) -> Path | None:
    """Load a simple dotenv file without overriding existing environment variables."""
    configured_path = path or os.getenv("PROJECT_SETUP_ENV_FILE", ".env")
    candidate = Path(configured_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    if not candidate.is_file():
        return None

    for line_number, raw_line in enumerate(candidate.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ValueError(
                f"Invalid environment entry in {candidate} at line {line_number}: expected NAME=value"
            )
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not ENV_KEY.fullmatch(key):
            raise ValueError(
                f"Invalid environment variable name '{key}' in {candidate} at line {line_number}"
            )
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)
    return candidate.resolve()


def _compact_detail(text: str, fallback: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[0] if lines else fallback


def get_gh_auth_status() -> GhAuthStatus:
    gh = shutil.which("gh")
    if not gh:
        return GhAuthStatus(False, False, "GitHub CLI is not installed or is not available on PATH")
    try:
        result = subprocess.run(
            [gh, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return GhAuthStatus(True, False, "`gh auth status` timed out after 10 seconds")
    except OSError as exc:
        return GhAuthStatus(True, False, f"Could not execute `gh auth status`: {exc}")
    detail = _compact_detail(
        result.stdout if result.returncode == 0 else result.stderr,
        "GitHub CLI authentication is valid" if result.returncode == 0 else "GitHub CLI authentication is invalid",
    )
    return GhAuthStatus(True, result.returncode == 0, detail)


def _app_private_key() -> str | None:
    key = os.environ.get("PROJECT_SETUP_APP_PRIVATE_KEY")
    if key and key.strip():
        return key.strip()
    filename = os.environ.get("PROJECT_SETUP_APP_PRIVATE_KEY_FILE")
    if filename and filename.strip():
        return Path(filename).expanduser().read_text(encoding="utf-8").strip()
    return None


def app_is_configured() -> bool:
    load_env_file()
    return bool(os.environ.get("PROJECT_SETUP_APP_ID", "").strip() and _app_private_key())


def _app_installation_token(repo: str | None) -> str | None:
    if not app_is_configured():
        return None
    app_id = os.environ["PROJECT_SETUP_APP_ID"].strip()
    try:
        import jwt
    except ImportError as exc:
        raise SystemExit(
            "GitHub App authentication requires the optional dependency. "
            "Install GPA with `pip install github-project-setup[app]`."
        ) from exc
    now = datetime.now(UTC)
    app_jwt = jwt.encode(
        {"iat": int((now - timedelta(seconds=60)).timestamp()), "exp": int((now + timedelta(minutes=9)).timestamp()), "iss": app_id},
        _app_private_key(),
        algorithm="RS256",
    )
    app_client = GitHubClient(app_jwt)
    installation_id = os.environ.get("PROJECT_SETUP_APP_INSTALLATION_ID", "").strip()
    if not repo:
        raise SystemExit("GitHub App authentication requires --repo or GITHUB_REPOSITORY.")
    _, name = split_repo(repo)
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo) or name in {".", ".."}:
        raise ValueError("Invalid repository for GitHub App installation")
    installation = app_client.request_json("GET", f"{API_BASE}/repos/{repo}/installation")
    resolved = str(installation.get("id") or "")
    if not resolved.isdecimal() or (installation_id and installation_id != resolved):
        raise SystemExit("GitHub App installation does not match the target repository.")
    response = app_client.request_json(
        "POST", f"{API_BASE}/app/installations/{resolved}/access_tokens", {"repositories": [name]}
    )
    token = str(response.get("token") or "")
    if not token:
        raise SystemExit("GitHub App did not return an installation access token.")
    return token


def get_token_source(repo: str | None = None, *, mint: bool = True) -> tuple[str | None, str]:
    load_env_file()
    mode = os.environ.get("PROJECT_SETUP_AUTH", "auto").strip().lower() or "auto"
    if mode not in {"auto", "app", "token"}:
        raise ValueError("PROJECT_SETUP_AUTH must be auto, app, or token")
    workflow_token = os.environ.get("PROJECT_SETUP_TOKEN", "").strip()
    if workflow_token:
        if mode == "app" and mint:
            # This endpoint requires an installation token. Never fall back to a PAT.
            installation = GitHubClient(workflow_token).request_json(
                "GET", f"{API_BASE}/installation/repositories?per_page=1"
            )
            if not isinstance(installation, dict) or not installation.get("repositories"):
                raise ValueError("Unverified installation credential")
        return workflow_token, "github-app" if mode == "app" else "PROJECT_SETUP_TOKEN"
    if mode in {"auto", "app"} and app_is_configured():
        if not mint:
            return None, "github-app-configured"
        token = _app_installation_token(repo)
        if token:
            return token, "github-app"
    if mode == "app":
        return None, "github-app-missing"
    for variable in ("GITHUB_TOKEN", "GH_TOKEN", "PROJECT_SETUP_PAT"):
        token = os.environ.get(variable)
        if token and token.strip():
            return token.strip(), variable
    gh = shutil.which("gh")
    if not gh:
        return None, "missing"
    try:
        result = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None, "gh-invalid"
    token = result.stdout.strip() if result.returncode == 0 else ""
    return (token, "gh") if token else (None, "gh-invalid")


def get_token(repo: str | None = None) -> str | None:
    return get_token_source(repo)[0]


def get_project_pat() -> str | None:
    load_env_file()
    token = os.environ.get("PROJECT_SETUP_PAT")
    return token.strip() if token and token.strip() else None


def split_repo(repo: str) -> tuple[str, str]:
    if "/" not in repo:
        raise ValueError("repository must use owner/name format")
    owner, name = repo.split("/", 1)
    if not owner or not name:
        raise ValueError("repository must use owner/name format")
    return owner, name


def _validate_github_api_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "api.github.com":
        raise ValueError(f"Unsupported GitHub API URL: {url}")


class _GitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow only the validated GitHub API origin; never send a bearer elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _validate_github_api_url(req.full_url)
            _validate_github_api_url(newurl)
        except ValueError:
            raise ValueError("GitHub API redirect to unsupported origin") from None
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            authorization = req.get_header("Authorization")
            if authorization:
                # urllib normally strips unredirected headers, even on same-origin redirects.
                redirected.add_unredirected_header("Authorization", authorization)
        return redirected


def _open_github_request(request: urllib.request.Request, *, timeout: int):
    # Use a request-local opener, not urllib's process-global default. Every redirect
    # (including a chain of renames) goes through the same origin validation.
    return urllib.request.build_opener(_GitHubRedirectHandler()).open(request, timeout=timeout)


T = TypeVar("T")


class AmbiguousResponse(RuntimeError):
    """The mutation response cannot prove whether GitHub committed the write."""


def mutate_with_readback(write: Callable[[], T], readback: Callable[[], T | None]) -> T:
    """Never replay an uncertain write. A fresh read must prove the desired state."""
    try:
        return write()
    except (GitHubRequestError, TimeoutError, ConnectionError, IncompleteRead, AmbiguousResponse, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if isinstance(exc, GitHubRequestError) and exc.status != 0 and exc.status < 500:
            raise
        confirmed = readback()
        if confirmed is None:
            raise
        return confirmed


def graphql_nodes(
    client: GitHubClient,
    query: str,
    variables: dict[str, Any],
    path: tuple[str, ...],
    *,
    required: tuple[str, ...] = ("id",),
    require_total: bool = False,
) -> list[dict[str, Any]]:
    """Read an entire Project connection before exposing any nodes to a writer."""
    result: list[dict[str, Any]] = []
    cursors: set[str] = set()
    ids: set[str] = set()
    cursor = None
    total = None
    context = ".".join(path)
    while True:
        page = client.graphql(query, {**variables, "cursor": cursor})
        for key in path:
            page = page.get(key) if isinstance(page, dict) else None
        if not isinstance(page, dict):
            raise RuntimeError(f"Incomplete Project connection {context}")
        info, nodes = page.get("pageInfo"), page.get("nodes")
        if not isinstance(info, dict) or not isinstance(info.get("hasNextPage"), bool) or not isinstance(nodes, list):
            raise RuntimeError(f"Incomplete Project page {context}")
        if require_total or "totalCount" in page or total is not None:
            count = page.get("totalCount")
            if type(count) is not int or count < 0 or (total is not None and count != total):
                raise RuntimeError(f"Invalid or changed Project count for {context}")
            total = count
        for node in nodes:
            if not isinstance(node, dict) or any(not node.get(key) for key in required):
                raise RuntimeError(f"Incomplete Project node in {context}")
            if "id" in node:
                node_id = node["id"]
                if not isinstance(node_id, str) or not node_id.strip() or node_id in ids:
                    raise RuntimeError(f"Invalid or duplicate Project node ID in {context}")
                ids.add(node_id)
            result.append(node)
        if not info["hasNextPage"]:
            if total is not None and total != len(result):
                raise RuntimeError(f"Incomplete Project listing for {context}")
            return result
        cursor = info.get("endCursor")
        if not nodes or not isinstance(cursor, str) or not cursor.strip() or cursor in cursors:
            raise RuntimeError(f"Missing or repeated Project cursor for {context}")
        cursors.add(cursor)


class _LinkedPage(list):
    def __init__(self, items: list, link: str):
        super().__init__(items)
        self.link = link


class GitHubClient:
    def __init__(self, token: str, *, source: str = ""):
        self.source = source
        self.token = token.strip()
        self.schema_cache: dict[str, list[dict]] = {}
        self.metrics: dict[str, int | None] = {
            "reads": 0, "writes": 0, "retries": 0, "rate_remaining": None, "rate_reset": None,
        }

    def _record_rate(self, headers: Any) -> None:
        for header, key in (("X-RateLimit-Remaining", "rate_remaining"), ("X-RateLimit-Reset", "rate_reset")):
            value = headers.get(header) if headers else None
            if isinstance(value, str) and value.isdecimal():
                self.metrics[key] = int(value)

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": API_VERSION,
            "Content-Type": "application/json",
            "User-Agent": "github-project-setup",
        }
        return headers

    def request_json(self, method: str, url: str, payload: Any = None, accept: str = "application/vnd.github+json") -> Any:
        normalized_method = method.upper()
        _validate_github_api_url(url)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        retry_allowed = normalized_method in IDEMPOTENT_METHODS or (
            normalized_method == "POST" and url == GRAPHQL_URL and isinstance(payload, dict)
            and re.match(r"query\b", str(payload.get("query", "")).lstrip()) is not None
        )
        counter = "reads" if retry_allowed else "writes"
        for attempt in range(1, 6):
            request = urllib.request.Request(
                url,
                data=data,
                headers=self._headers(accept),
                method=normalized_method,
            )
            if self.token:
                request.add_unredirected_header("Authorization", f"Bearer {self.token}")
            self.metrics[counter] += 1
            if attempt > 1:
                self.metrics["retries"] += 1
            try:
                with _open_github_request(
                    request,
                    timeout=HTTP_TIMEOUT_SECONDS,
                ) as response:
                    body = response.read().decode("utf-8")
                    headers = getattr(response, "headers", None)
                    self._record_rate(headers)
                    result = json.loads(body) if body else {}
                    if isinstance(result, list) and headers and headers.get("Link"):
                        return _LinkedPage(result, headers["Link"])
                    return result
            except urllib.error.HTTPError as exc:
                self._record_rate(exc.headers)
                details = exc.read().decode("utf-8", errors="replace")
                if retry_allowed and exc.code in RETRYABLE_HTTP_STATUS and attempt < 5:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    wait_seconds = int(retry_after) if retry_after and retry_after.isdigit() else 2 ** attempt
                    if wait_seconds > HTTP_TIMEOUT_SECONDS:
                        raise GitHubRequestError(normalized_method, url, exc.code, details) from exc
                    time.sleep(wait_seconds)
                    continue
                raise GitHubRequestError(normalized_method, url, exc.code, details) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, IncompleteRead) as exc:
                if retry_allowed and attempt < 5:
                    wait_seconds = 2 ** attempt
                    time.sleep(wait_seconds)
                    continue
                raise GitHubRequestError(normalized_method, url, 0, str(getattr(exc, "reason", exc))) from exc
        raise RuntimeError("GitHub request exhausted retries")

    def paginated(self, url: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        parsed = urllib.parse.urlsplit(url)
        params = [(k, v) for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                  if k not in ("page", "per_page")]
        seen_urls: set[str] = set()
        seen_pages: set[tuple] = set()
        page = 1
        next_url = None
        while True:
            query = urllib.parse.urlencode([*params, ("per_page", 100), ("page", page)])
            target = next_url or parsed._replace(query=query).geturl()
            _validate_github_api_url(target)
            if target in seen_urls:
                raise RuntimeError("Repeated GitHub REST pagination link")
            seen_urls.add(target)
            batch = self.request_json("GET", target)
            if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
                raise RuntimeError(f"Expected a list of objects from paginated GitHub endpoint: {url}")
            if batch:
                signature = tuple(item.get("id") or json.dumps(item, sort_keys=True) for item in batch)
                if signature in seen_pages:
                    raise RuntimeError("Repeated GitHub REST page")
                seen_pages.add(signature)
            items.extend(batch)
            if isinstance(batch, _LinkedPage):
                match = re.search(r'<([^>]+)>;\s*rel="next"', batch.link)
                if not match:
                    if 'rel="next"' in batch.link:
                        raise RuntimeError("Invalid GitHub REST next link")
                    return items
                next_url = match[1]
            elif next_url or len(batch) < 100:
                return items
            page += 1

    def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.request_json("POST", GRAPHQL_URL, {"query": query, "variables": variables or {}})
        error = AmbiguousResponse if query.lstrip().startswith("mutation") else RuntimeError
        if not isinstance(response, dict):
            raise error("Invalid GraphQL response")
        if response.get("errors"):
            raise error(f"GraphQL error: {json.dumps(response['errors'], ensure_ascii=False)}")
        if not isinstance(response.get("data"), dict):
            raise error("Missing GraphQL data")
        return response["data"]

    def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        return self.request_json("GET", f"{API_BASE}/repos/{repo}/issues/{number}")

    def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        return self.request_json(
            "POST",
            f"{API_BASE}/repos/{repo}/issues",
            {"title": title, "body": body, "labels": labels},
        )

    def update_issue(self, repo: str, number: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self.request_json("PATCH", f"{API_BASE}/repos/{repo}/issues/{number}", payload)

    def list_issue_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.paginated(f"{API_BASE}/repos/{repo}/issues/{number}/comments")

    def create_issue_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        return self.request_json("POST", f"{API_BASE}/repos/{repo}/issues/{number}/comments", {"body": body})

    def update_issue_comment(self, repo: str, comment_id: int, body: str) -> dict[str, Any]:
        return self.request_json("PATCH", f"{API_BASE}/repos/{repo}/issues/comments/{comment_id}", {"body": body})

    def delete_issue_comment(self, repo: str, comment_id: int) -> dict[str, Any]:
        return self.request_json("DELETE", f"{API_BASE}/repos/{repo}/issues/comments/{comment_id}")


def require_client(repo: str | None = None) -> GitHubClient:
    token, source = get_token_source(repo)
    if not token:
        gh = get_gh_auth_status()
        gh_guidance = (
            f"GitHub CLI status: {gh.detail}.\n" if gh.installed else "GitHub CLI is not installed.\n"
        )
        raise SystemExit(
            "No GitHub token is available.\n"
            f"{gh_guidance}"
            "Fix: configure PROJECT_SETUP_APP_ID and a private key (recommended), set PROJECT_SETUP_PAT, set GITHUB_TOKEN/GH_TOKEN, "
            "or repair the CLI session with `gh auth login`."
        )
    if source == "gh-invalid":
        raise SystemExit("GitHub CLI authentication is invalid. Fix: run `gh auth login` and retry.")
    return GitHubClient(token, source=source)


def _aggregate_repositories(repo: str | None, config: dict) -> list[str]:
    # Validate before touching credentials. Import lazily to avoid a circular dependency.
    from .manifest import REPOSITORY, validate_manifest

    validate_manifest(config)
    if config.get("profile") != "aggregate":
        raise ValueError("Scoped Project authentication requires an aggregate profile")
    repos = sorted({r.casefold() for source in config["aggregate"]["sources"] for r in source["repositories"]})
    if not isinstance(repo, str) or not re.fullmatch(REPOSITORY, repo) or repo.casefold() not in repos:
        raise ValueError("Repository outside the aggregate manifest")
    return repos


def _verify_installation_scope(token: str, repositories: list[str]) -> None:
    """Prove exact installation scope using the token itself; never infer access from public visibility."""
    client = GitHubClient(token)
    expected = set(repositories)
    seen = set()
    total = None
    for page in range(1, 7):
        try:
            response = client.request_json("GET", f"{API_BASE}/installation/repositories?per_page=100&page={page}")
        except Exception:
            raise ValueError("Unable to verify aggregate installation credential") from None
        if not isinstance(response, dict):
            raise ValueError("Unverified aggregate installation credential")
        count, rows = response.get("total_count"), response.get("repositories")
        if (type(count) is not int or count != len(expected) or
                (total is not None and count != total) or not isinstance(rows, list) or not rows):
            raise ValueError("Aggregate installation token scope does not match the manifest")
        total = count
        for row in rows:
            name = row.get("full_name") if isinstance(row, dict) else None
            if not isinstance(name, str) or name.casefold() not in expected or name.casefold() in seen:
                raise ValueError("Aggregate installation token scope does not match the manifest")
            seen.add(name.casefold())
        if seen == expected:
            return
    raise ValueError("Incomplete aggregate installation credential scope")


def _aggregate_app_client(repo: str | None, config: dict) -> GitHubClient:
    repositories = _aggregate_repositories(repo, config)
    if len(repositories) > 500:
        raise ValueError("Aggregate exceeds GitHub App repository scope limit")
    projects = [config["aggregate"]["destination"], *(s["project"] for s in config["aggregate"]["sources"])]
    owners = {r.split("/")[0] for r in repositories}
    if len(owners) != 1 or any(p["owner"].casefold() not in owners for p in projects):
        raise ValueError("Aggregate App scope must use one installation owner for all repositories and Projects")
    token = os.environ.get("PROJECT_SETUP_TOKEN", "").strip()
    if token:
        _verify_installation_scope(token, repositories)
        return GitHubClient(token, source="github-app")
    if not app_is_configured():
        raise SystemExit("Aggregate GitHub App authentication requires an installation credential.")
    try:
        import jwt
    except ImportError as exc:
        raise SystemExit("Install GPA with github-project-setup[app] to use GitHub App authentication.") from exc
    try:
        app_id = os.environ["PROJECT_SETUP_APP_ID"].strip()
        now = datetime.now(UTC)
        app_jwt = jwt.encode(
            {"iat": int((now - timedelta(seconds=60)).timestamp()),
             "exp": int((now + timedelta(minutes=9)).timestamp()), "iss": app_id},
            _app_private_key(), algorithm="RS256",
        )
        app_client = GitHubClient(app_jwt)
        configured_id = os.environ.get("PROJECT_SETUP_APP_INSTALLATION_ID", "").strip()
        resolved = None
        for repository in repositories:
            installation = app_client.request_json("GET", f"{API_BASE}/repos/{repository}/installation")
            if not isinstance(installation, dict):
                raise ValueError("Invalid installation response")
            identity = str(installation.get("id") or "")
            account = installation.get("account") or {}
            if (not identity.isdecimal() or (configured_id and configured_id != identity)
                    or (resolved is not None and resolved != identity)
                    or str(account.get("login", "")).casefold() not in owners
                    or str(installation.get("app_id", "")) != app_id):
                raise ValueError("Installation mismatch")
            resolved = identity
        response = app_client.request_json(
            "POST", f"{API_BASE}/app/installations/{resolved}/access_tokens",
            {"repositories": [r.split("/")[1] for r in repositories]},
        )
        token = response.get("token") if isinstance(response, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Invalid installation token response")
    except Exception:
        raise ValueError("Unable to mint scoped aggregate installation credential; check App and installation identities.") from None
    _verify_installation_scope(token, repositories)
    return GitHubClient(token, source="github-app")


def project_auth_available() -> bool:
    """Check local credentials for the selected Projects auth mode, without minting or API calls."""
    load_env_file()
    mode = os.environ.get("PROJECT_SETUP_AUTH", "auto").strip().lower() or "auto"
    if mode not in {"auto", "app", "token"}:
        raise ValueError("PROJECT_SETUP_AUTH must be auto, app, or token")
    workflow_token = os.environ.get("PROJECT_SETUP_TOKEN", "").strip()
    if workflow_token:
        # get_token_source prioritizes the workflow token; only explicit app mode
        # treats it as a Project-capable App credential.
        return mode == "app" or bool(get_project_pat())
    if mode in {"app", "auto"}:
        try:
            if app_is_configured():
                return True
        except (OSError, UnicodeError):
            return False
    return mode != "app" and bool(get_project_pat())


def require_project_client(repo: str | None = None, *, aggregate_config: dict | None = None) -> GitHubClient:
    if aggregate_config is not None:
        _aggregate_repositories(repo, aggregate_config)
        load_env_file()
        mode = os.environ.get("PROJECT_SETUP_AUTH", "auto").strip().lower() or "auto"
        if mode not in {"auto", "app", "token"}:
            raise ValueError("PROJECT_SETUP_AUTH must be auto, app, or token")
        # Do not silently drop down to a PAT when an App credential has been selected.
        if mode == "app" or (mode == "auto" and
                             (os.environ.get("PROJECT_SETUP_TOKEN", "").strip() or app_is_configured())):
            return _aggregate_app_client(repo, aggregate_config)
        # Explicit legacy token operation remains supported; Board.verify independently checks
        # the repository and Project authorities before constructing or applying a plan.
        token = get_project_pat()
        if not token:
            raise SystemExit("Aggregate Projects v2 requires a scoped GitHub App or PROJECT_SETUP_PAT.")
        return GitHubClient(token, source="PROJECT_SETUP_PAT")

    token, source = get_token_source(repo)
    if source == "github-app-missing":
        raise SystemExit("GitHub App authentication required for Projects v2.")
    if source == "github-app" and token:
        return GitHubClient(token, source=source)
    token = get_project_pat()
    if not token:
        raise SystemExit(
            "GitHub Projects v2 requires PROJECT_SETUP_PAT.\n"
            "Fix:\n"
            "  1. GitHub profile picture > Settings > Developer settings.\n"
            "  2. Personal access tokens > Tokens (classic) > Generate new token (classic).\n"
            "  3. Select the `repo` and `project` scopes.\n"
            "  4. Copy .env.example to .env and set PROJECT_SETUP_PAT=<token>.\n"
            "  5. Run `make doctor` before retrying.\n"
            "The repository-scoped github.token cannot create or synchronize Projects v2."
        )
    return GitHubClient(token)
