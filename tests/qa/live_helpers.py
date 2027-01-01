"""Shared operations for the disposable live Q.A repository."""

from __future__ import annotations

import os
import re
import urllib.parse

from project_setup.github import API_BASE, GitHubClient


def sandbox_client(repo: str) -> GitHubClient:
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repo) or repo.split("/")[-1] in {".", ".."}:
        raise SystemExit("QA_REPOSITORY must use owner/repository format.")
    if repo.casefold() == os.getenv("GITHUB_REPOSITORY", "").strip().casefold():
        raise SystemExit("Refusing live Q.A tests against the source repository.")
    configured = os.getenv("QA_REPOSITORY", "").strip()
    if configured and configured.casefold() != repo.casefold():
        raise SystemExit("The requested sandbox differs from QA_REPOSITORY.")
    token = os.getenv("PROJECT_SETUP_PAT", "").strip()
    if not token:
        raise SystemExit("Configure QA_PROJECT_SETUP_PAT in the qa environment for live tests.")
    return GitHubClient(token)


def delete_project(client: GitHubClient, project_id: str) -> None:
    mutation = """
    mutation($project:ID!) {
      deleteProjectV2(input:{projectId:$project}) { projectV2 { id } }
    }
    """
    client.graphql(mutation, {"project": project_id})


def encoded_ref(branch: str) -> str:
    return urllib.parse.quote(f"heads/{branch}", safe="/")


def branch_sha(client: GitHubClient, repo: str, branch: str) -> str:
    ref = client.request_json("GET", f"{API_BASE}/repos/{repo}/git/ref/{encoded_ref(branch)}")
    return ref["object"]["sha"]


def create_branch(client: GitHubClient, repo: str, branch: str, sha: str) -> None:
    client.request_json(
        "POST",
        f"{API_BASE}/repos/{repo}/git/refs",
        {"ref": f"refs/heads/{branch}", "sha": sha},
    )


def delete_branch(client: GitHubClient, repo: str, branch: str) -> None:
    if not branch.startswith("qa/") or any(part in {"", ".", ".."} for part in branch.split("/")):
        raise ValueError("Refusing to delete a branch outside the QA namespace")
    client.request_json("DELETE", f"{API_BASE}/repos/{repo}/git/refs/{encoded_ref(branch)}")
