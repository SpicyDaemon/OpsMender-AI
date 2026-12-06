"""Azure DevOps Repos and Boards adapter."""

from __future__ import annotations

import base64
from typing import Any


from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    allowed_fields,
    unpinned,
)
from backend.integrations.http import (
    connector_http_client,
    HttpClientFactory,
    default_http_client,
    path_segment,
    required,
    response_error,
)
from backend.integrations.probe import probe, rejected, sign_in_page
from backend.integrations.registry import (
    AZURE_API_VERSION,
    checked_setting,
    register_adapter,
)


def with_api_version(
    connector: IntegrationConnector, params: dict[str, Any] | None
) -> dict[str, Any] | None:
    """A request's query with the connector's API version, for a request
    that names one (CI-14, M1-193)."""
    if not params or "api-version" not in params:
        return params
    version = checked_setting(connector, "api_version", AZURE_API_VERSION)
    return {**params, "api-version": version}


#: Sent on every Azure DevOps and Azure Pipelines request: ask for a 401
#: rather than the sign-in page a token that is not accepted would
#: otherwise draw (M1-151, M1-191).
SUPPRESS_SIGN_IN = {"X-TFS-FedAuthRedirect": "Suppress"}


def judged(provider: str, response) -> tuple[Any, IntegrationResult | None]:
    """The ``(response, failure)`` of an Azure DevOps answer.

    A refusal (400 and above) is a failure as for every adapter. A 203 is
    the sign-in page of a token Azure DevOps did not accept: a rejected
    credential in every action, never content (M1-191). Only the status is
    read, so a repository file that is an HTML page, answered 200, is still
    returned as the file.
    """
    if response.status_code >= 400:
        return None, response_error(provider, response)
    if response.status_code == 203:
        return None, sign_in_page(provider)
    return response, None


# What a work item's fields object may set (M1-152). Not System.Tags,
# which an update replaces. An admin allows more in the connector's
# Additional updatable fields.
_WORK_ITEM_FIELDS = frozenset(
    {
        "System.Title",
        "System.Description",
        "System.State",
        "System.Reason",
        "System.AssignedTo",
        "System.AreaPath",
        "System.IterationPath",
        "System.History",
        "Microsoft.VSTS.Common.Priority",
        "Microsoft.VSTS.Common.Severity",
    }
)


async def prove_identity(
    provider: str, request, *, limited: bool = False
) -> tuple[IntegrationResult | None, bool]:
    """Read the connection data: why it does not show a signed-in user (or
    ``None``), and whether it proved one.

    A public project answers an anonymous caller, so reading it proves no
    token; the connection data names the caller (M1-151). Observed on a
    public organization, a malformed token is served as an anonymous caller
    ("Anonymous", a "System:PublicAccess" descriptor), which fails here, and
    a well formed wrong PAT draws 401. Which PAT scope the connection data
    needs is not confirmed, so with ``limited`` a refusal there (401 or 403)
    proves nothing either way: the caller must then show it is no anonymous
    one with ``prove_private_project``.
    """
    data, failure = await probe(
        provider,
        request,
        expect=lambda body: (
            isinstance(body, dict) and isinstance(body.get("authenticatedUser"), dict)
        ),
        limited="any" if limited else None,
    )
    if failure or data is None:
        return failure, False
    user = data["authenticatedUser"]
    marks = " ".join(
        str(user.get(key) or "")
        for key in ("descriptor", "subjectDescriptor", "providerDisplayName")
    ).lower()
    if not user.get("id") or any(
        mark in marks for mark in ("anonymous", "unauthenticated", "publicaccess")
    ):
        return rejected(provider, "it answered for an anonymous user"), False
    return None, True


async def prove_private_project(
    provider: str, request, project: str
) -> IntegrationResult | None:
    """Why reading the project does not prove the token, or ``None``.

    For a token refused the connection data: only a private project
    (Projects - Get, ``visibility``: ``private`` or ``public``) answers no
    anonymous caller, as Bitbucket's private repository does.
    """
    data, failure = await probe(
        provider, request, expect="id", scope=f"project '{project}'"
    )
    if failure:
        return failure
    if str(data.get("visibility") or "").lower() != "private":
        return IntegrationResult.failure(
            f"{provider} could not prove the token: it may not read the "
            f"connection data, and the project '{project}' is public, so "
            "reading it proves nothing. Give the token a scope that can read "
            "the connection data or the profile, or set a private project as "
            "the default."
        )
    return None


class AzureDevOpsAdapter(IntegrationAdapter):
    kind = "azure_devops"
    capabilities = (
        IntegrationCapability("test_connection", "Validate Azure DevOps access."),
        IntegrationCapability("get_repository", "Read repository metadata."),
        IntegrationCapability("get_file", "Read a repository file."),
        IntegrationCapability("list_pull_requests", "List pull requests."),
        IntegrationCapability(
            "create_pull_request",
            "Create a pull request.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "merge_pull_request",
            "Complete a pull request.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
        IntegrationCapability("get_work_item", "Read a Boards work item."),
        IntegrationCapability(
            "create_work_item",
            "Create a Boards work item.",
            classification="caution",
            mutating=True,
        ),
        IntegrationCapability(
            "update_work_item",
            "Update a Boards work item.",
            classification="caution",
            mutating=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        if connector.base_url:
            return connector.base_url.rstrip("/")
        organization = required(connector.config.get("organization"), "organization")
        return f"https://dev.azure.com/{path_segment(organization, 'organization')}"

    @staticmethod
    def _headers(
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> dict[str, str]:
        token = required(auth.get("access_token") or auth.get("token"), "token")
        if connector.auth_type == "oauth":
            return {"Authorization": f"Bearer {token}"}
        encoded = base64.b64encode(f":{token}".encode()).decode()
        return {"Authorization": f"Basic {encoded}"}

    @staticmethod
    def _project(connector: IntegrationConnector, project: str | None) -> str:
        return required(project or connector.config.get("project"), "project")

    @staticmethod
    def _repo(connector: IntegrationConnector, repository: str | None) -> str:
        return required(repository or connector.config.get("repository"), "repository")

    async def _request(self, connector, auth, method, path, **kwargs):
        headers = {**self._headers(connector, auth), **SUPPRESS_SIGN_IN}
        headers.update(kwargs.pop("headers", {}))
        kwargs["params"] = with_api_version(connector, kwargs.get("params"))
        async with connector_http_client(self._factory()) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=headers,
                **kwargs,
            )
        return judged("Azure DevOps", response)

    async def test_connection(self, connector, auth):
        project = str(connector.config.get("project") or "").strip()
        failure, proven = await prove_identity(
            "Azure DevOps",
            self._request(connector, auth, "GET", "/_apis/connectionData"),
            limited=bool(project),
        )
        if failure:
            return failure
        repository = str(connector.config.get("repository") or "").strip()
        if not project:
            return IntegrationResult.success(
                detail="Azure DevOps accepted the token. No default project is "
                "set, so none was checked."
            )
        if not proven:
            failure = await prove_private_project(
                "Azure DevOps",
                self._request(
                    connector,
                    auth,
                    "GET",
                    f"/_apis/projects/{path_segment(project, 'project')}",
                    params={"api-version": "7.1"},
                ),
                project,
            )
            if failure:
                return failure
            if not repository:
                return IntegrationResult.success(
                    detail=f"Azure DevOps accepted the token for the private "
                    f"project '{project}'."
                )
        # Read the deepest default: the token must reach it.
        path = f"/_apis/projects/{path_segment(project, 'project')}"
        scope = f"project '{project}'"
        if repository:
            path = (
                f"/{path_segment(project, 'project')}/_apis/git/repositories/"
                f"{path_segment(repository, 'repository')}"
            )
            scope = f"repository '{repository}' of project '{project}'"
        _, failure = await probe(
            "Azure DevOps",
            self._request(
                connector,
                auth,
                "GET",
                path,
                params={"api-version": "7.1"},
            ),
            expect="id",
            scope=scope,
        )
        return failure or IntegrationResult.success(
            detail=f"Azure DevOps accepted the token for the {scope}."
        )

    async def get_repository(
        self, connector, auth, project: str | None = None, repository: str | None = None
    ):
        project = self._project(connector, project)
        repository = self._repo(connector, repository)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/{path_segment(project, 'project')}/_apis/git/repositories/{path_segment(repository, 'repository')}",
            params={"api-version": "7.1"},
        )
        return failure or IntegrationResult.success(repository=response.json())

    async def get_file(
        self,
        connector,
        auth,
        path: str,
        project: str | None = None,
        repository: str | None = None,
        ref: str = "main",
    ):
        project = self._project(connector, project)
        repository = self._repo(connector, repository)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/{path_segment(project, 'project')}/_apis/git/repositories/{path_segment(repository, 'repository')}/items",
            params={
                "api-version": "7.1",
                "path": required(path, "path"),
                "includeContent": "true",
                "versionDescriptor.version": ref,
                "versionDescriptor.versionType": "branch",
            },
        )
        if failure:
            return failure
        content_type = response.headers.get("content-type", "")
        content = (
            response.json().get("content") if "json" in content_type else response.text
        )
        return IntegrationResult.success(
            file={"path": path, "ref": ref, "content": content}
        )

    async def list_pull_requests(
        self,
        connector,
        auth,
        project: str | None = None,
        repository: str | None = None,
        status: str = "active",
    ):
        project = self._project(connector, project)
        repository = self._repo(connector, repository)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/{path_segment(project, 'project')}/_apis/git/repositories/"
            f"{path_segment(repository, 'repository')}/pullrequests",
            params={
                "api-version": "7.1",
                "searchCriteria.status": status,
            },
        )
        return failure or IntegrationResult.success(
            pull_requests=response.json().get("value", [])
        )

    async def create_pull_request(
        self,
        connector,
        auth,
        title: str,
        source_branch: str,
        target_branch: str,
        project: str | None = None,
        repository: str | None = None,
        description: str | None = None,
    ):
        project = self._project(connector, project)
        repository = self._repo(connector, repository)
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/{path_segment(project, 'project')}/_apis/git/repositories/"
            f"{path_segment(repository, 'repository')}/pullrequests",
            params={"api-version": "7.1"},
            json={
                "title": required(title, "title"),
                "description": description or "",
                "sourceRefName": f"refs/heads/{required(source_branch, 'source_branch')}",
                "targetRefName": f"refs/heads/{required(target_branch, 'target_branch')}",
            },
        )
        return failure or IntegrationResult.success(pull_request=response.json())

    async def merge_pull_request(
        self,
        connector,
        auth,
        pull_request_id: int,
        project: str | None = None,
        repository: str | None = None,
        last_merge_source_commit: str | None = None,
        delete_source_branch: bool = False,
        squash: bool = False,
    ):
        path = self._pull_request_path(connector, pull_request_id, project, repository)
        if not last_merge_source_commit:
            return unpinned("azure_devops.merge_pull_request", "source commit")
        # The source commit is read again just before completing, and sent
        # as lastMergeSourceCommit: a commit pushed after the approval stops
        # the merge here.
        current, failure = await self._source_commit(connector, auth, path)
        if failure:
            return failure
        if current != last_merge_source_commit:
            return IntegrationResult.failure(
                f"The pull request's source commit is now {current[:40]}, not "
                f"{last_merge_source_commit[:40]} as approved; it was not "
                "completed. Ask for the merge again."
            )
        payload: dict[str, Any] = {
            "status": "completed",
            "lastMergeSourceCommit": {"commitId": last_merge_source_commit},
            "completionOptions": {
                "deleteSourceBranch": bool(delete_source_branch),
                "mergeStrategy": "squash" if squash else "noFastForward",
            },
        }
        response, failure = await self._request(
            connector,
            auth,
            "PATCH",
            path,
            params={"api-version": "7.1"},
            json=payload,
        )
        return failure or IntegrationResult.success(merge=response.json())

    async def pin_merge_pull_request(
        self,
        connector,
        auth,
        pull_request_id: int,
        project: str | None = None,
        repository: str | None = None,
        **_: Any,
    ):
        """The pull request's source commit, read before the approval
        (M1-152)."""
        path = self._pull_request_path(connector, pull_request_id, project, repository)
        current, failure = await self._source_commit(connector, auth, path)
        return failure or IntegrationResult.success(last_merge_source_commit=current)

    def _pull_request_path(self, connector, pull_request_id, project, repository):
        project = self._project(connector, project)
        repository = self._repo(connector, repository)
        return (
            f"/{path_segment(project, 'project')}/_apis/git/repositories/"
            f"{path_segment(repository, 'repository')}/pullrequests/{int(pull_request_id)}"
        )

    async def _source_commit(self, connector, auth, path):
        response, failure = await self._request(
            connector, auth, "GET", path, params={"api-version": "7.1"}
        )
        if failure:
            return None, failure
        commit = (response.json().get("lastMergeSourceCommit") or {}).get("commitId")
        return required(commit, "source commit"), None

    async def get_work_item(
        self, connector, auth, work_item_id: int, project: str | None = None
    ):
        project = self._project(connector, project)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/{path_segment(project, 'project')}/_apis/wit/workitems/{int(work_item_id)}",
            params={"api-version": "7.1", "$expand": "relations"},
        )
        return failure or IntegrationResult.success(work_item=response.json())

    @staticmethod
    def _patch(fields: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "op": "add",
                "path": f"/fields/{name}",
                "value": value,
            }
            for name, value in fields.items()
        ]

    async def create_work_item(
        self,
        connector,
        auth,
        title: str,
        project: str | None = None,
        work_item_type: str = "Task",
        description: str | None = None,
        fields: dict[str, Any] | None = None,
    ):
        project = self._project(connector, project)
        values = (
            dict(
                allowed_fields(
                    "azure_devops.create_work_item",
                    fields,
                    _WORK_ITEM_FIELDS,
                    connector.config.get("updatable_fields"),
                )
            )
            if fields
            else {}
        )
        values["System.Title"] = required(title, "title")
        if description is not None:
            values["System.Description"] = description
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/{path_segment(project, 'project')}/_apis/wit/workitems/"
            f"${path_segment(work_item_type, 'work_item_type')}",
            params={"api-version": "7.1"},
            headers={"Content-Type": "application/json-patch+json"},
            json=self._patch(values),
        )
        return failure or IntegrationResult.success(work_item=response.json())

    async def update_work_item(
        self,
        connector,
        auth,
        work_item_id: int,
        fields: dict[str, Any],
        project: str | None = None,
    ):
        project = self._project(connector, project)
        fields = allowed_fields(
            "azure_devops.update_work_item",
            fields,
            _WORK_ITEM_FIELDS,
            connector.config.get("updatable_fields"),
        )
        response, failure = await self._request(
            connector,
            auth,
            "PATCH",
            f"/{path_segment(project, 'project')}/_apis/wit/workitems/{int(work_item_id)}",
            params={"api-version": "7.1"},
            headers={"Content-Type": "application/json-patch+json"},
            json=self._patch(fields),
        )
        return failure or IntegrationResult.success(work_item=response.json())


register_adapter(AzureDevOpsAdapter())
