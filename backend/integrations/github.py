"""GitHub REST adapter for repository, issue, and pull-request workflows."""

from __future__ import annotations

import base64
import time
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
import jwt

from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    retargeted,
    unpinned,
)
from backend.integrations.http import (
    connector_http_client,
    default_http_client,
    path_segment,
    path_value,
    status_text,
)
from backend.integrations.probe import probe
from backend.integrations.registry import register_adapter


def _required(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} is required")
    return text


class GitHubAdapter(IntegrationAdapter):
    kind = "github"
    capabilities = (
        IntegrationCapability(
            "test_connection",
            "Validate GitHub credentials and API reachability.",
        ),
        IntegrationCapability(
            "get_repository",
            "Read repository metadata.",
        ),
        IntegrationCapability(
            "get_file",
            "Read a repository file.",
        ),
        IntegrationCapability(
            "list_issues",
            "List repository issues.",
        ),
        IntegrationCapability(
            "create_issue",
            "Create an issue.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "comment_issue",
            "Comment on an issue or pull request.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "create_pull_request",
            "Create a pull request.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "merge_pull_request",
            "Merge a pull request.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
        IntegrationCapability(
            "link_commit_to_incident",
            "Link a commit to an OpsMender incident.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "link_pull_request_to_incident",
            "Link a pull request to an OpsMender incident.",
            classification="caution",
            mutating=True,
        ),
    )

    def __init__(
        self,
        *,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._http_client_factory = http_client_factory or default_http_client

    @staticmethod
    def _base_url(connector: IntegrationConnector) -> str:
        raw = (connector.base_url or "https://api.github.com").rstrip("/")
        parsed = urlparse(raw)
        # The same server as the save-time address check sees it: a trailing
        # dot does not make another host (M1-157).
        host = (parsed.hostname or "").lower().rstrip(".")
        # GitHub.com and GitHub Enterprise Cloud with data residency
        # (api.<subdomain>.ghe.com) serve the API at the root; Enterprise
        # Server serves it under /api/v3.
        hosted = host == "api.github.com" or (
            host.startswith("api.") and host.endswith(".ghe.com")
        )
        if parsed.path in {"", "/"} and not hosted:
            return raw + "/api/v3"
        return raw

    @staticmethod
    def _repo(
        connector: IntegrationConnector,
        owner: str | None,
        repo: str | None,
    ) -> tuple[str, str]:
        return (
            _required(owner or connector.config.get("owner"), "owner"),
            _required(repo or connector.config.get("repo"), "repo"),
        )

    async def _token(
        self,
        client: httpx.AsyncClient,
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> str:
        if connector.auth_type == "pat":
            return _required(auth.get("token"), "token")
        existing = auth.get("installation_token")
        if existing:
            return str(existing)
        app_id = _required(auth.get("app_id"), "app_id")
        installation_id = _required(auth.get("installation_id"), "installation_id")
        private_key = _required(auth.get("private_key"), "private_key")
        now = int(time.time())
        app_jwt = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": app_id},
            private_key,
            algorithm="RS256",
        )
        response = await client.post(
            f"{self._base_url(connector)}/app/installations/"
            f"{path_segment(installation_id, 'installation_id')}/access_tokens",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {app_jwt}",
                "X-GitHub-Api-Version": str(
                    connector.config.get("api_version") or "2022-11-28"
                ),
            },
        )
        if response.status_code >= 400:
            raise RuntimeError(self._error(response))
        return _required(response.json().get("token"), "installation token")

    @staticmethod
    def _error(response: httpx.Response) -> str:
        try:
            body = response.json()
            detail = body.get("message") if isinstance(body, dict) else None
        except ValueError:
            detail = None
        return status_text("GitHub", response) + (f": {detail}" if detail else "")

    async def _request(
        self,
        connector: IntegrationConnector,
        auth: dict[str, Any],
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> tuple[httpx.Response | None, IntegrationResult | None]:
        async with connector_http_client(self._http_client_factory()) as client:
            token = await self._token(client, connector, auth)
            response = await client.request(
                method,
                f"{self._base_url(connector)}{path}",
                params=params,
                json=json_body,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": str(
                        connector.config.get("api_version") or "2022-11-28"
                    ),
                },
            )
        if response.status_code >= 400:
            return None, IntegrationResult.failure(self._error(response))
        return response, None

    async def test_connection(self, connector, auth):
        if connector.config.get("repo"):
            # Read the default repository: it proves the credential and that
            # it reaches what the connector works on (M1-151).
            owner, repo = self._repo(connector, None, None)
            name = f"{owner}/{repo}"
            data, failure = await probe(
                "GitHub",
                self._request(
                    connector,
                    auth,
                    "GET",
                    f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}",
                ),
                expect="full_name",
                scope=f"repository '{name}'",
            )
            if failure:
                return failure
            permissions = data.get("permissions")
            access = (
                " It may read the repository but not write to it."
                if isinstance(permissions, dict) and not permissions.get("push")
                else ""
            )
            return IntegrationResult.success(
                detail=f"GitHub accepted the credential for repository {name}.{access}"
            )
        app = connector.auth_type == "app"
        data, failure = await probe(
            "GitHub",
            self._request(
                connector, auth, "GET", "/installation/repositories" if app else "/user"
            ),
            expect="total_count" if app else "login",
        )
        if failure:
            return failure
        identity = "installation" if app else data["login"]
        return IntegrationResult.success(
            detail=f"GitHub accepted the credential ({identity}). No default "
            "repository is set, so none was checked."
        )

    async def get_repository(
        self, connector, auth, owner: str | None = None, repo: str | None = None
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}",
        )
        if failure:
            return failure
        data = response.json()
        return IntegrationResult.success(
            repository={
                "full_name": data.get("full_name"),
                "default_branch": data.get("default_branch"),
                "private": data.get("private"),
                "html_url": data.get("html_url"),
            }
        )

    async def get_file(
        self,
        connector,
        auth,
        path: str,
        owner: str | None = None,
        repo: str | None = None,
        ref: str | None = None,
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/contents/"
            f"{path_value(path, 'path')}",
            params={"ref": ref} if ref else None,
        )
        if failure:
            return failure
        data = response.json()
        content = data.get("content")
        decoded = None
        if content and data.get("encoding") == "base64":
            decoded = base64.b64decode(content).decode("utf-8", errors="replace")
        return IntegrationResult.success(
            file={
                "path": data.get("path"),
                "sha": data.get("sha"),
                "size": data.get("size"),
                "html_url": data.get("html_url"),
                "content": decoded,
            }
        )

    async def list_issues(
        self,
        connector,
        auth,
        owner: str | None = None,
        repo: str | None = None,
        state: str = "open",
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/issues",
            params={"state": state, "per_page": 100},
        )
        if failure:
            return failure
        issues = [
            {
                "number": item.get("number"),
                "title": item.get("title"),
                "state": item.get("state"),
                "html_url": item.get("html_url"),
            }
            for item in response.json()
            if "pull_request" not in item
        ]
        return IntegrationResult.success(issues=issues)

    async def create_issue(
        self,
        connector,
        auth,
        title: str,
        owner: str | None = None,
        repo: str | None = None,
        body: str | None = None,
        labels: list[str] | None = None,
    ):
        owner, repo = self._repo(connector, owner, repo)
        payload = {"title": _required(title, "title")}
        if body is not None:
            payload["body"] = body
        if labels:
            payload["labels"] = labels
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/issues",
            json_body=payload,
        )
        if failure:
            return failure
        data = response.json()
        return IntegrationResult.success(
            issue={
                "number": data.get("number"),
                "title": data.get("title"),
                "html_url": data.get("html_url"),
            }
        )

    async def comment_issue(
        self,
        connector,
        auth,
        issue_number: int,
        body: str,
        owner: str | None = None,
        repo: str | None = None,
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/issues/{int(issue_number)}/comments",
            json_body={"body": _required(body, "body")},
        )
        if failure:
            return failure
        data = response.json()
        return IntegrationResult.success(
            comment={"id": data.get("id"), "html_url": data.get("html_url")}
        )

    async def create_pull_request(
        self,
        connector,
        auth,
        title: str,
        head: str,
        base: str,
        owner: str | None = None,
        repo: str | None = None,
        body: str | None = None,
        draft: bool = False,
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/pulls",
            json_body={
                "title": _required(title, "title"),
                "head": _required(head, "head"),
                "base": _required(base, "base"),
                "body": body,
                "draft": bool(draft),
            },
        )
        if failure:
            return failure
        data = response.json()
        return IntegrationResult.success(
            pull_request={
                "number": data.get("number"),
                "title": data.get("title"),
                "html_url": data.get("html_url"),
            }
        )

    async def merge_pull_request(
        self,
        connector,
        auth,
        pull_number: int,
        owner: str | None = None,
        repo: str | None = None,
        sha: str | None = None,
        merge_method: str = "merge",
        base_branch: str | None = None,
    ):
        owner, repo = self._repo(connector, owner, repo)
        if not sha:
            return unpinned("github.merge_pull_request", "head commit")
        if not base_branch:
            return unpinned("github.merge_pull_request", "base branch")
        # GitHub's merge call takes only the head commit, so the base branch
        # is read again just before merging (M1-192).
        pull, failure = await self._pull(connector, auth, owner, repo, pull_number)
        if failure:
            return failure
        moved = retargeted(pull["base"], base_branch)
        if moved:
            return moved
        # GitHub refuses the merge (409) when the head is no longer this
        # commit, so a commit pushed after the approval is never merged.
        payload = {"merge_method": merge_method, "sha": sha}
        response, failure = await self._request(
            connector,
            auth,
            "PUT",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/pulls/{int(pull_number)}/merge",
            json_body=payload,
        )
        if failure:
            return failure
        return IntegrationResult.success(merge=response.json())

    async def pin_merge_pull_request(
        self,
        connector,
        auth,
        pull_number: int,
        owner: str | None = None,
        repo: str | None = None,
        **_: Any,
    ):
        """The pull request's head commit and base branch, read before the
        approval (M1-152, M1-192), with the repository it is in."""
        owner, repo = self._repo(connector, owner, repo)
        pull, failure = await self._pull(connector, auth, owner, repo, pull_number)
        if failure:
            return failure
        return IntegrationResult.success(
            owner=owner, repo=repo, sha=pull["head"], base_branch=pull["base"]
        )

    async def _pull(self, connector, auth, owner, repo, pull_number):
        """The pull request's head commit and base branch."""
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/pulls/{int(pull_number)}",
        )
        if failure:
            return None, failure
        body = response.json()
        return {
            "head": _required((body.get("head") or {}).get("sha"), "head commit"),
            "base": _required((body.get("base") or {}).get("ref"), "base branch"),
        }, None

    async def link_commit_to_incident(
        self,
        connector,
        auth,
        incident_id: str,
        sha: str,
        owner: str | None = None,
        repo: str | None = None,
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/commits/"
            f"{path_segment(sha, 'sha')}",
        )
        if failure:
            return failure
        data = response.json()
        message = ((data.get("commit") or {}).get("message") or "").splitlines()
        return IntegrationResult.success(
            integration_link={
                "incident_id": _required(incident_id, "incident_id"),
                "reference_type": "commit",
                "external_id": data.get("sha") or sha,
                "url": _required(data.get("html_url"), "commit html_url"),
                "title": message[0] if message else str(sha),
                "reference_meta": {"owner": owner, "repo": repo},
            }
        )

    async def link_pull_request_to_incident(
        self,
        connector,
        auth,
        incident_id: str,
        pull_number: int,
        owner: str | None = None,
        repo: str | None = None,
    ):
        owner, repo = self._repo(connector, owner, repo)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/repos/{path_segment(owner, 'owner')}/{path_segment(repo, 'repo')}/pulls/{int(pull_number)}",
        )
        if failure:
            return failure
        data = response.json()
        return IntegrationResult.success(
            integration_link={
                "incident_id": _required(incident_id, "incident_id"),
                "reference_type": "pull_request",
                "external_id": str(data.get("number") or pull_number),
                "url": _required(data.get("html_url"), "pull request html_url"),
                "title": data.get("title"),
                "reference_meta": {"owner": owner, "repo": repo},
            }
        )


register_adapter(GitHubAdapter())
