"""Terraform Cloud, Argo CD, and Ansible Automation integration adapters."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx

from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    unpinned,
)
from backend.integrations.http import (
    bounded,
    connector_http_client,
    HttpClientFactory,
    default_http_client,
    path_segment,
    required,
    response_error,
    untrusted_certificate,
)
from backend.integrations.probe import probe
from backend.integrations.registry import (
    ANSIBLE_API_PREFIX,
    checked_setting,
    register_adapter,
)

# OpsMender's own bound on a queued run's message (M1-195) and on a
# discard's comment (M1-200); Terraform's own limit was not found in its
# documentation.
_RUN_MESSAGE_LIMIT = 2_000
# Terraform's answers to a discard that refuse it, so the run was not
# discarded: the token refused (401), the action not allowed (403), the run
# not found or not visible to the token (404), the run not paused for
# confirmation (409). After any other answer, or none, the discard may have
# been queued.
_DISCARD_REFUSED = re.compile(r"Terraform Cloud HTTP (401|403|404|409)\b")


def _discard_comment(comment: Any) -> Any:
    """``comment`` when it is text within the bound, else a ValueError: the
    contract lets a number stand for a string, and it would be sent as a
    JSON number."""
    if comment is not None and not isinstance(comment, str):
        raise ValueError("comment must be text.")
    return bounded(comment, "comment", _RUN_MESSAGE_LIMIT)


class TerraformCloudAdapter(IntegrationAdapter):
    kind = "terraform_cloud"
    shown_pins = frozenset({"run_workspace_name"})
    capabilities = (
        IntegrationCapability("test_connection", "Validate Terraform Cloud access."),
        IntegrationCapability("list_workspaces", "List organization workspaces."),
        IntegrationCapability("get_workspace", "Read workspace metadata."),
        IntegrationCapability("list_runs", "List workspace runs."),
        IntegrationCapability("get_run", "Read run and plan status."),
        IntegrationCapability(
            "plan",
            "Queue a speculative Terraform plan.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
        IntegrationCapability(
            "apply",
            "Apply an approved Terraform run.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
        # A run that apply can confirm later (M1-195). Queuing it changes
        # the workspace's run queue and may hold its lock until the run is
        # applied or discarded, so it is asked like an apply.
        IntegrationCapability(
            "create_run",
            "Queue a Terraform run that plans and then waits for confirmation "
            "(auto-apply off). It takes the workspace's run queue and may "
            "lock the workspace until it is applied or discarded. Confirm it "
            "later with apply and the run_id this returns, or let it go with "
            "discard_run.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
        # A run that is not to be applied (M1-200). A discarded run can never
        # be applied, so it is asked like an apply.
        IntegrationCapability(
            "discard_run",
            "Discard a Terraform run that waits for confirmation, so it is "
            "never applied. Only a run Terraform reports as discardable is "
            "discarded: a run still waiting for its turn in the queue may be "
            "refused, and a run that is planning or applying is refused; "
            "such a run is handled in Terraform itself, as Terraform allows.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        return (connector.base_url or "https://app.terraform.io/api/v2").rstrip("/")

    @staticmethod
    def _headers(auth: dict[str, Any]) -> dict[str, str]:
        token = required(auth.get("api_key") or auth.get("token"), "api_key")
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/vnd.api+json",
        }

    @staticmethod
    def _organization(connector: IntegrationConnector, organization=None) -> str:
        return required(
            organization or connector.config.get("organization"), "organization"
        )

    async def _request(self, connector, auth, method, path, **kwargs):
        async with connector_http_client(self._factory()) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=self._headers(auth),
                **kwargs,
            )
        return (
            (None, response_error("Terraform Cloud", response))
            if response.status_code >= 400
            else (response, None)
        )

    async def test_connection(self, connector, auth):
        organization = self._organization(connector)
        workspace = str(connector.config.get("workspace_id") or "").strip()
        if workspace:
            # Runs are read and applied in the default workspace: read it
            # (M1-151).
            _, failure = await probe(
                "Terraform Cloud",
                self._request(
                    connector,
                    auth,
                    "GET",
                    f"/workspaces/{path_segment(workspace, 'workspace_id')}",
                ),
                expect=lambda body: (
                    isinstance(body, dict)
                    and isinstance(body.get("data"), dict)
                    and body["data"].get("id") is not None
                ),
                scope=f"workspace '{workspace}'",
            )
            return failure or IntegrationResult.success(
                detail=f"Terraform Cloud accepted the token for workspace {workspace}."
            )
        _, failure = await probe(
            "Terraform Cloud",
            self._request(
                connector,
                auth,
                "GET",
                f"/organizations/{path_segment(organization, 'organization')}/workspaces",
                params={"page[size]": 1},
            ),
            expect="data",
            scope=f"organization '{organization}'",
        )
        return failure or IntegrationResult.success(
            detail=f"Terraform Cloud accepted the token for organization "
            f"{organization}. No default workspace is set, so none was checked."
        )

    async def list_workspaces(self, connector, auth, organization: str | None = None):
        organization = path_segment(
            self._organization(connector, organization), "organization"
        )
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/organizations/{organization}/workspaces",
        )
        return failure or IntegrationResult.success(
            workspaces=response.json().get("data", [])
        )

    async def get_workspace(self, connector, auth, workspace_id: str):
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/workspaces/{path_segment(workspace_id, 'workspace_id')}",
        )
        return failure or IntegrationResult.success(
            workspace=response.json().get("data")
        )

    async def list_runs(self, connector, auth, workspace_id: str | None = None):
        workspace_id = required(
            workspace_id or connector.config.get("workspace_id"), "workspace_id"
        )
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            "/runs",
            params={"filter[workspace][id]": workspace_id},
        )
        return failure or IntegrationResult.success(
            runs=response.json().get("data", [])
        )

    async def get_run(self, connector, auth, run_id: str):
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/runs/{path_segment(run_id, 'run_id')}",
        )
        return failure or IntegrationResult.success(run=response.json().get("data"))

    async def plan(
        self,
        connector,
        auth,
        workspace_id: str | None = None,
        message: str | None = None,
        refresh_only: bool = False,
        variables: dict[str, Any] | None = None,
    ):
        workspace_id = required(
            workspace_id or connector.config.get("workspace_id"), "workspace_id"
        )
        attributes: dict[str, Any] = {
            "message": message or "OpsMender speculative plan",
            "plan-only": True,
        }
        if refresh_only:
            attributes["refresh-only"] = True
        if variables:
            attributes["variables"] = [
                {"key": str(key), "value": str(value)}
                for key, value in variables.items()
            ]
        payload = {
            "data": {
                "type": "runs",
                "attributes": attributes,
                "relationships": {
                    "workspace": {"data": {"type": "workspaces", "id": workspace_id}}
                },
            }
        }
        response, failure = await self._request(
            connector, auth, "POST", "/runs", json=payload
        )
        return failure or IntegrationResult.success(run=response.json().get("data"))

    async def create_run(
        self,
        connector,
        auth,
        workspace_id: str | None = None,
        message: str | None = None,
        workspace_name: str | None = None,
        workspace_organization: str | None = None,
        workspace_locked: bool | str | None = None,
        current_run: str | None = None,
    ):
        workspace_id = required(
            workspace_id or connector.config.get("workspace_id"), "workspace_id"
        )
        bounded(message, "message", _RUN_MESSAGE_LIMIT)
        if not workspace_name:
            return unpinned("terraform_cloud.create_run", "workspace")
        # Read again just before queuing: still in the connector's
        # organization, the one the approver saw, and auto-apply still
        # reported off.
        workspace, refused = await self._runnable_workspace(
            connector, auth, workspace_id
        )
        if refused:
            return refused
        if workspace_organization and (
            str(workspace_organization) != workspace["organization"]
        ):
            return IntegrationResult.failure(
                f"Workspace {str(workspace_id)[:80]} is now in the organization "
                f"'{workspace['organization']}', not "
                f"'{str(workspace_organization)[:80]}' as approved; no run was "
                "queued."
            )
        payload = {
            "data": {
                "type": "runs",
                "attributes": {
                    "message": message or "Queued through OpsMender",
                    # Not speculative, so apply can confirm it; never applied
                    # without that confirmation.
                    "plan-only": False,
                    "auto-apply": False,
                },
                "relationships": {
                    "workspace": {"data": {"type": "workspaces", "id": workspace_id}}
                },
            }
        }
        response, failure = await self._request(
            connector, auth, "POST", "/runs", json=payload
        )
        if failure:
            hint = ""
            if str(failure.error).startswith(
                ("Terraform Cloud HTTP 401", "Terraform Cloud HTTP 403")
            ):
                # A refusal of the token: one cause it can have.
                hint = (
                    " If the connector uses an organization API token: HCP "
                    "Terraform does not let organization tokens start runs; "
                    "use a team or user token."
                )
            return IntegrationResult.failure(
                f"{failure.error}. No run was queued.{hint}"
            )
        data = response.json().get("data") or {}
        return IntegrationResult.success(
            run_id=data.get("id"),
            workspace_id=workspace_id,
            status=(data.get("attributes") or {}).get("status"),
            # Terraform plans the run, then waits: nothing is applied until
            # an approved apply confirms this run.
            needs_confirmation=True,
            next_step=(
                "Terraform plans the run first. apply can confirm it only once "
                "get_run shows it planned and confirmable; an apply before "
                "then is refused. A run queued behind another waits for it. "
                "Once it waits for confirmation, a run that is not to be "
                "applied can be discarded with discard_run."
            ),
            run=data,
        )

    async def pin_create_run(
        self,
        connector,
        auth,
        workspace_id: str | None = None,
        message: str | None = None,
        **_: Any,
    ):
        """The workspace the run is queued in, read before the approval
        (M1-195): its name and organization, whether it is locked, and its
        current run, so the approver knows whether the run will wait. A
        workspace outside the connector's organization, or one whose
        auto-apply is not reported off, is refused."""
        workspace_id = required(
            workspace_id or connector.config.get("workspace_id"), "workspace_id"
        )
        bounded(message, "message", _RUN_MESSAGE_LIMIT)
        workspace, refused = await self._runnable_workspace(
            connector, auth, workspace_id
        )
        if refused:
            return refused
        current = workspace["current_run"]
        if current:
            current = f"{current} ({await self._run_status(connector, auth, current)})"
        return IntegrationResult.success(
            workspace_id=workspace_id,
            workspace_name=workspace["name"],
            workspace_organization=workspace["organization"],
            workspace_locked=workspace["locked"],
            current_run=current or "none",
        )

    async def _run_status(self, connector, auth, run_id) -> str:
        """The status of the workspace's current run, which says whether the
        new run waits behind it. Any failure of this one read is shown as
        "status not read", with no provider text, and never refuses."""
        try:
            response, failure = await self._request(
                connector, auth, "GET", f"/runs/{path_segment(run_id, 'run_id')}"
            )
            if failure:
                return "status not read"
            status = response.json()["data"]["attributes"].get("status")
        except Exception:  # noqa: BLE001 - shown, never refused
            return "status not read"
        return str(status) if status else "status not reported"

    async def _runnable_workspace(self, connector, auth, workspace_id):
        """The workspace as read when a run may be queued there, or the
        refusal."""
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/workspaces/{path_segment(workspace_id, 'workspace_id')}",
        )
        if failure:
            return None, failure
        data = response.json().get("data") or {}
        attributes = data.get("attributes") or {}
        relationships = data.get("relationships") or {}
        organization = (
            (relationships.get("organization") or {}).get("data") or {}
        ).get("id")
        configured = self._organization(connector)
        shown = str(workspace_id)[:80]
        if organization != configured:
            return None, IntegrationResult.failure(
                f"Workspace {shown} belongs to the organization "
                f"'{str(organization)[:80]}', not '{configured}', the connector's "
                "organization; no run was queued."
            )
        if attributes.get("auto-apply") is not False:
            # A safeguard: the run is created with auto-apply off, which
            # HCP Terraform documents as overriding the workspace's setting,
            # but that every Terraform Enterprise version honours it is not
            # confirmed, and an unreported setting is not known to be off.
            return None, IntegrationResult.failure(
                f"Workspace {shown} has auto-apply on, or does not report the "
                "setting. OpsMender queues runs only on workspaces with "
                "auto-apply off: the run would ask Terraform not to apply "
                "by itself, but that every Terraform Enterprise version "
                "honours this is not confirmed. No run was queued. Use plan "
                "for a speculative plan, or turn auto-apply off on the workspace."
            )
        current = ((relationships.get("current-run") or {}).get("data") or {}).get("id")
        return {
            "name": str(attributes.get("name") or workspace_id),
            "organization": organization,
            # Shown as read: a workspace that does not report it is not
            # shown as unlocked.
            "locked": (
                attributes["locked"]
                if isinstance(attributes.get("locked"), bool)
                else "not reported"
            ),
            "current_run": str(current) if current else None,
        }, None

    async def apply(
        self,
        connector,
        auth,
        run_id: str,
        comment: str | None = None,
        run_workspace_id: str | None = None,
        # Shown on the approval beside the opaque id; the id is what is
        # checked, so a workspace renamed since does not stop the apply.
        run_workspace_name: str | None = None,
    ):
        if not run_workspace_id:
            return unpinned("terraform_cloud.apply", "run's workspace")
        refused = await self._run_still(
            connector, auth, run_id, run_workspace_id, "confirmable", "applied"
        )
        if refused:
            return refused
        payload = {"comment": comment or "Approved through OpsMender"}
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/runs/{path_segment(run_id, 'run_id')}/actions/apply",
            json=payload,
        )
        # Terraform queues the apply; it has not run when this returns.
        return failure or IntegrationResult.success(
            apply_queued=True,
            run_id=run_id,
            workspace_id=run_workspace_id,
            status_code=response.status_code,
        )

    async def pin_apply(self, connector, auth, run_id: str, **_: Any):
        """The run's workspace, read before the approval (M1-152). A run of
        a workspace outside the connector's organization is refused."""
        return await self._pinned_run(connector, auth, run_id, "confirmable", "applied")

    async def discard_run(
        self,
        connector,
        auth,
        run_id: str,
        comment: str | None = None,
        run_workspace_id: str | None = None,
        # Shown on the approval beside the opaque id, as for apply.
        run_workspace_name: str | None = None,
    ):
        _discard_comment(comment)
        if not run_workspace_id:
            return unpinned("terraform_cloud.discard_run", "run's workspace")
        refused = await self._run_still(
            connector, auth, run_id, run_workspace_id, "discardable", "discarded"
        )
        if refused:
            return refused
        path = f"/runs/{path_segment(run_id, 'run_id')}/actions/discard"
        unknown = (
            f"whether run {run_id} was discarded is not known. Read it with "
            "get_run before asking again."
        )
        try:
            response, failure = await self._request(
                connector,
                auth,
                "POST",
                path,
                json={"comment": comment or "Discarded through OpsMender"},
            )
        except httpx.HTTPError as exc:
            # A timeout or a lost connection: Terraform may have queued it.
            return IntegrationResult.failure(
                f"Terraform Cloud did not answer the discard "
                f"({type(exc).__name__}); {unknown}"
            )
        if failure:
            if _DISCARD_REFUSED.match(str(failure.error)):
                return IntegrationResult.failure(
                    f"{failure.error}; it was not discarded."
                )
            # A server or gateway error can come after Terraform queued it.
            return IntegrationResult.failure(f"{failure.error}; {unknown}")
        # Terraform queues the discard; it has not happened when this returns.
        return IntegrationResult.success(
            discard_queued=True,
            run_id=run_id,
            workspace_id=run_workspace_id,
            status_code=response.status_code,
        )

    async def pin_discard_run(
        self, connector, auth, run_id: str, comment: str | None = None, **_: Any
    ):
        """The run's workspace, read before the approval, as for apply
        (M1-200). A run Terraform does not report as discardable is
        refused, and so is a comment that is not text or is too long."""
        _discard_comment(comment)
        return await self._pinned_run(
            connector, auth, run_id, "discardable", "discarded"
        )

    async def _run_still(self, connector, auth, run_id, workspace_id, able, done):
        """The run read again just before ``apply`` or ``discard_run``: the
        refusal unless it is still a run of the workspace the approver saw
        and Terraform still reports it ``able`` to be ``done``."""
        run, failure = await self._run(connector, auth, run_id)
        if failure:
            return failure
        if run["workspace_id"] != workspace_id:
            return IntegrationResult.failure(
                f"Run {run_id} belongs to workspace {run['workspace_id']}, not "
                f"{workspace_id} as approved; it was not {done}."
            )
        if not run[able]:
            return IntegrationResult.failure(
                f"Run {run_id} is {run['status'] or 'in another state'} and "
                f"cannot be {done} now; it was not {done}."
            )
        return None

    async def _pinned_run(self, connector, auth, run_id, able, done):
        """The run's workspace, read before the approval: a run of a
        workspace outside the connector's organization, or one Terraform
        does not report ``able`` to be ``done``, is refused."""
        run, failure = await self._run(connector, auth, run_id)
        if failure:
            return failure
        workspace = path_segment(run["workspace_id"], "workspace_id")
        response, failure = await self._request(
            connector, auth, "GET", f"/workspaces/{workspace}"
        )
        if failure:
            return failure
        data = response.json().get("data") or {}
        relationships = data.get("relationships") or {}
        organization = (
            (relationships.get("organization") or {}).get("data") or {}
        ).get("id")
        configured = self._organization(connector)
        if organization != configured:
            return IntegrationResult.failure(
                f"Run {run_id} belongs to a workspace of the organization "
                f"'{organization}', not '{configured}', the connector's "
                "organization."
            )
        if not run[able]:
            return IntegrationResult.failure(
                f"Run {run_id} is {run['status'] or 'in another state'} and "
                f"cannot be {done}."
            )
        # The workspace's name, so the approver reads more than a ws- id
        # (M1-192); none when Terraform gives none, whatever the call said.
        name = (data.get("attributes") or {}).get("name")
        return IntegrationResult.success(
            run_workspace_id=run["workspace_id"],
            run_workspace_name=str(name) if name else None,
        )

    async def _run(self, connector, auth, run_id):
        response, failure = await self._request(
            connector, auth, "GET", f"/runs/{path_segment(run_id, 'run_id')}"
        )
        if failure:
            return None, failure
        data = response.json().get("data") or {}
        attributes = data.get("attributes") or {}
        workspace = (
            ((data.get("relationships") or {}).get("workspace") or {}).get("data") or {}
        ).get("id")
        actions = attributes.get("actions") or {}
        return {
            "workspace_id": required(workspace, "run workspace"),
            "status": attributes.get("status"),
            # Terraform's own word on what the run can take now; no list of
            # statuses is kept here (M1-200).
            "confirmable": bool(actions.get("is-confirmable")),
            # Only a real true: a missing flag, or the text "false", is not
            # taken as discardable.
            "discardable": actions.get("is-discardable") is True,
        }, None


class ArgoCDAdapter(IntegrationAdapter):
    kind = "argocd"
    capabilities = (
        IntegrationCapability("test_connection", "Validate Argo CD access."),
        IntegrationCapability("list_applications", "List Argo CD applications."),
        IntegrationCapability(
            "get_application", "Read application health and sync status."
        ),
        IntegrationCapability("get_diff", "Read managed-resource diff state."),
        IntegrationCapability(
            "sync",
            "Synchronize an Argo CD application.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
        IntegrationCapability(
            "rollback",
            "Roll back an Argo CD application.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        return required(connector.base_url, "base_url").rstrip("/")

    @staticmethod
    def _headers(auth: dict[str, Any]) -> dict[str, str]:
        token = required(
            auth.get("access_token") or auth.get("token") or auth.get("api_key"),
            "token",
        )
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def _application(connector: IntegrationConnector, application=None) -> str:
        return required(
            application or connector.config.get("application"), "application"
        )

    async def _request(self, connector, auth, method, path, **kwargs):
        async with connector_http_client(self._factory()) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=self._headers(auth),
                **kwargs,
            )
        return (
            (None, response_error("Argo CD", response))
            if response.status_code >= 400
            else (response, None)
        )

    async def test_connection(self, connector, auth):
        """Prove the token on a route that needs it.

        The old probe read ``/api/v1/version``, which Argo CD does not serve
        (404 on v3.6.1), so a working token tested as an error; the route
        that does exist, ``/api/version``, answers without a token and would
        have passed a wrong one. The answer has to be Argo CD's own: a page
        from a proxy or from the web interface is not proof of anything
        (M1-145).

        With anonymous access on, Argo CD serves a wrong token as the
        anonymous user, who may read applications, so the session's user
        info is read first: Argo CD answers it whatever the token, and
        ``loggedIn`` is true only for a token it signed in (M1-191). It
        gives no reason for a token it did not sign in; the application
        read that follows does, as a 401, when anonymous access is off.
        """
        userinfo, failure, _ = await self._test_read(
            connector, auth, "/api/v1/session/userinfo", None, None
        )
        if failure:
            return failure
        signed_in = userinfo.get("loggedIn") is True
        application = str(connector.config.get("application") or "").strip()
        path = "/api/v1/applications"
        params: dict[str, Any] | None = {"fields": "items.metadata.name"}
        if application:
            path += f"/{path_segment(application, 'application')}"
            params = None
        body, failure, refused = await self._test_read(
            connector, auth, path, params, application
        )
        if not signed_in and (failure is None or refused in (403, 404)):
            # Served, or refused the application, as a caller without a
            # credential: the token was not signed in, so what the read
            # shows says nothing about the token or the application. A
            # 401 (with Argo CD's reason) and an address problem keep
            # their own messages.
            return IntegrationResult.failure(
                "Argo CD did not sign the token in and served the request as "
                "it serves one without a credential, which it does when "
                "anonymous access is on or authentication is turned off on "
                "the server: the token is not proven. Create a new token and "
                "save it in the connector; on a server with authentication "
                "turned off, Test cannot prove a token."
            )
        if failure:
            return failure
        if application:
            metadata = body.get("metadata")
            name = metadata.get("name") if isinstance(metadata, dict) else None
            if name != application:
                return IntegrationResult.failure(
                    "The base URL answered, but not with the application "
                    f"'{application}'. Enter the address of argocd-server."
                )
            return IntegrationResult.success(
                detail=(
                    f"Argo CD accepted the token; application '{application}' "
                    "is readable."
                )
            )
        if "items" not in body:
            return IntegrationResult.failure(
                "The base URL answered, but not with Argo CD's application "
                "list. Enter the address of argocd-server."
            )
        count = len(body.get("items") or [])
        return IntegrationResult.success(
            detail=(
                f"Argo CD accepted the token; {count} application(s) are "
                "visible to it. No default application is set."
            )
        )

    async def _test_read(self, connector, auth, path, params, application):
        """One read of Test: Argo CD's JSON object, or why there is none,
        and the status of a refusal Argo CD itself answered."""
        try:
            async with connector_http_client(self._factory()) as client:
                response = await client.get(
                    f"{self._base(connector)}{path}",
                    headers=self._headers(auth),
                    params=params,
                )
        except httpx.ConnectError as exc:
            untrusted = untrusted_certificate("Argo CD", exc)
            if untrusted is None:
                raise
            return None, untrusted, None
        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            # Argo CD answers every API request, refusals included, with a
            # JSON object.
            return (
                None,
                IntegrationResult.failure(
                    "The base URL does not answer as an Argo CD API server "
                    f"(HTTP {status}, not JSON). Enter the address of "
                    "argocd-server."
                ),
                None,
            )
        if status >= 400:
            reason = response_error("Argo CD", response).error
            if status == 401:
                failure = IntegrationResult.failure(
                    f"Argo CD rejected the token ({reason}). Create a new "
                    "token and save it in the connector."
                )
            elif application and status in (403, 404):
                # Argo CD answers 403 both for an application that does not
                # exist and for one the token may not read.
                failure = IntegrationResult.failure(
                    "Argo CD accepted the token, but the application "
                    f"'{application}' was not found or the token may not read "
                    f"it ({reason})."
                )
            else:
                failure = IntegrationResult.failure(reason)
            return None, failure, status
        return body, None, None

    async def list_applications(self, connector, auth):
        response, failure = await self._request(
            connector, auth, "GET", "/api/v1/applications"
        )
        return failure or IntegrationResult.success(
            applications=response.json().get("items", [])
        )

    async def get_application(self, connector, auth, application: str | None = None):
        application = path_segment(
            self._application(connector, application), "application"
        )
        response, failure = await self._request(
            connector, auth, "GET", f"/api/v1/applications/{application}"
        )
        return failure or IntegrationResult.success(application=response.json())

    async def get_diff(self, connector, auth, application: str | None = None):
        application = path_segment(
            self._application(connector, application), "application"
        )
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/api/v1/applications/{application}/managed-resources",
        )
        return failure or IntegrationResult.success(
            resources=response.json().get("items", [])
        )

    async def sync(
        self,
        connector,
        auth,
        application: str | None = None,
        revision: str | None = None,
        prune: bool = False,
        dry_run: bool = False,
    ):
        application = path_segment(
            self._application(connector, application), "application"
        )
        payload: dict[str, Any] = {"prune": bool(prune), "dryRun": bool(dry_run)}
        if revision:
            payload["revision"] = revision
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/api/v1/applications/{application}/sync",
            json=payload,
        )
        return failure or IntegrationResult.success(operation=response.json())

    async def rollback(
        self, connector, auth, history_id: int, application: str | None = None
    ):
        application = path_segment(
            self._application(connector, application), "application"
        )
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/api/v1/applications/{application}/rollback",
            json={"id": int(history_id)},
        )
        return failure or IntegrationResult.success(operation=response.json())


class AnsibleControllerAdapter(IntegrationAdapter):
    kind = "ansible"
    capabilities = (
        IntegrationCapability(
            "test_connection", "Validate Ansible Automation Controller access."
        ),
        IntegrationCapability("list_job_templates", "List job templates."),
        IntegrationCapability("get_job_template", "Read job-template metadata."),
        IntegrationCapability("get_job", "Read automation job status."),
        IntegrationCapability(
            "launch",
            "Launch an Ansible Automation job template.",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
    )

    def __init__(self, *, http_client_factory: HttpClientFactory | None = None):
        self._factory = http_client_factory or default_http_client

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        return required(connector.base_url, "base_url").rstrip("/")

    @staticmethod
    def _headers(
        connector: IntegrationConnector, auth: dict[str, Any]
    ) -> dict[str, str]:
        token = auth.get("access_token") or auth.get("token")
        if token:
            return {"Authorization": f"Bearer {token}"}
        username = required(auth.get("username"), "username")
        password = required(auth.get("password"), "password")
        encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {encoded}"}

    async def _request(self, connector, auth, method, path, **kwargs):
        # The controller API's own path, or the platform gateway's (IA-13,
        # M1-193).
        if path.startswith(ANSIBLE_API_PREFIX):
            prefix = checked_setting(connector, "api_prefix", ANSIBLE_API_PREFIX)
            path = prefix + path[len(ANSIBLE_API_PREFIX) :]
        async with connector_http_client(self._factory()) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=self._headers(connector, auth),
                **kwargs,
            )
        return (
            (None, response_error("Ansible Automation Controller", response))
            if response.status_code >= 400
            else (response, None)
        )

    async def test_connection(self, connector, auth):
        # The ping route answers without a credential; the job templates,
        # which the connector launches, do not (M1-151).
        _, failure = await probe(
            "Ansible Automation Controller",
            self._request(
                connector,
                auth,
                "GET",
                "/api/v2/job_templates/",
                params={"page_size": 1},
            ),
            expect="results",
        )
        return failure or IntegrationResult.success(
            detail="Ansible Automation Controller accepted the credential."
        )

    async def list_job_templates(
        self, connector, auth, name: str | None = None, page_size: int = 100
    ):
        params: dict[str, Any] = {"page_size": min(max(int(page_size), 1), 200)}
        if name:
            params["name__icontains"] = name
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            "/api/v2/job_templates/",
            params=params,
        )
        return failure or IntegrationResult.success(
            job_templates=response.json().get("results", [])
        )

    async def get_job_template(self, connector, auth, template_id: int):
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/api/v2/job_templates/{int(template_id)}/",
        )
        return failure or IntegrationResult.success(job_template=response.json())

    async def get_job(self, connector, auth, job_id: int):
        response, failure = await self._request(
            connector, auth, "GET", f"/api/v2/jobs/{int(job_id)}/"
        )
        return failure or IntegrationResult.success(job=response.json())

    async def launch(
        self,
        connector,
        auth,
        template_id: int,
        extra_vars: dict[str, Any] | str | None = None,
        inventory: int | None = None,
        limit: str | None = None,
        job_tags: str | None = None,
    ):
        payload = self._launch_payload(extra_vars, inventory, limit, job_tags)
        # Checked when the approval is asked (pin_launch) and again here,
        # in case the template changed in between.
        refused = await self._launch_refusal(connector, auth, template_id, payload)
        if refused:
            return refused
        response, failure = await self._request(
            connector,
            auth,
            "POST",
            f"/api/v2/job_templates/{int(template_id)}/launch/",
            json=payload,
        )
        return failure or IntegrationResult.success(job=response.json())

    async def pin_launch(
        self,
        connector,
        auth,
        template_id: int,
        extra_vars: dict[str, Any] | str | None = None,
        inventory: int | None = None,
        limit: str | None = None,
        job_tags: str | None = None,
        **_: Any,
    ):
        """Read the template's launch prompts before the approval (M1-152),
        so nobody is asked to approve a launch that would be refused. It
        pins nothing."""
        payload = self._launch_payload(extra_vars, inventory, limit, job_tags)
        refused = await self._launch_refusal(connector, auth, template_id, payload)
        return refused or IntegrationResult.success()

    @staticmethod
    def _launch_payload(extra_vars, inventory, limit, job_tags) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if extra_vars:
            payload["extra_vars"] = extra_vars
        if inventory is not None:
            payload["inventory"] = inventory
        if limit:
            payload["limit"] = limit
        if job_tags:
            payload["job_tags"] = job_tags
        return payload

    async def _launch_refusal(
        self, connector, auth, template_id: int, payload: dict[str, Any]
    ) -> IntegrationResult | None:
        """Why the launch is refused, or ``None``. The controller drops a
        field its template does not prompt for and still launches: an
        approved limit of one host would run on the whole inventory."""
        ignored = await self._ignored_on_launch(connector, auth, template_id, payload)
        if isinstance(ignored, IntegrationResult):
            return ignored
        if not ignored:
            return None
        return IntegrationResult.failure(
            f"Job template {int(template_id)} does not prompt on launch for "
            f"{', '.join(ignored)}, so the controller would ignore "
            f"{'it' if len(ignored) == 1 else 'them'} and run with the "
            "template's own values. Nothing was launched. Enable "
            "'Prompt on launch' for these fields on the template, or "
            "launch without them."
        )

    async def _ignored_on_launch(
        self, connector, auth, template_id: int, payload: dict[str, Any]
    ) -> list[str] | IntegrationResult:
        """The launch fields the template would ignore, read from its launch
        requirements."""
        if not payload:
            return []
        path = f"/api/v2/job_templates/{int(template_id)}/launch/"
        response, failure = await self._request(connector, auth, "GET", path)
        if failure:
            return failure
        prompts = response.json()
        ignored = [
            name
            for name, flag in _LAUNCH_PROMPTS.items()
            if name in payload and name != "extra_vars" and not prompts.get(flag)
        ]
        if "extra_vars" in payload and not prompts.get("ask_variables_on_launch"):
            # Without "prompt for variables" only a survey's questions are
            # taken; any other variable is dropped.
            names = self._variable_names(payload["extra_vars"])
            survey: set[str] = set()
            if prompts.get("survey_enabled") and names is not None:
                response, failure = await self._request(
                    connector,
                    auth,
                    "GET",
                    f"/api/v2/job_templates/{int(template_id)}/survey_spec/",
                )
                if failure:
                    return IntegrationResult.failure(
                        f"Job template {int(template_id)} takes extra_vars only "
                        "as its survey's questions, and the survey could not "
                        f"be read ({failure.error}), so the variables could "
                        "not be checked. Nothing was launched."
                    )
                spec = response.json()
                items = spec.get("spec") if isinstance(spec, dict) else None
                survey = {
                    str(item.get("variable"))
                    for item in items or []
                    if isinstance(item, dict)
                }
            if names is None or not names <= survey:
                ignored.insert(0, "extra_vars")
        return ignored

    @staticmethod
    def _variable_names(extra_vars: Any) -> set[str] | None:
        """The variable names of ``extra_vars``, or ``None`` when they are
        given as text that is not a JSON object (YAML is not read)."""
        if isinstance(extra_vars, str):
            try:
                extra_vars = json.loads(extra_vars)
            except ValueError:
                return None
        if isinstance(extra_vars, dict):
            return {str(name) for name in extra_vars}
        return None


# Each launch field and the template flag that makes the controller take it.
_LAUNCH_PROMPTS = {
    "extra_vars": "ask_variables_on_launch",
    "inventory": "ask_inventory_on_launch",
    "limit": "ask_limit_on_launch",
    "job_tags": "ask_tags_on_launch",
}


register_adapter(TerraformCloudAdapter())
register_adapter(ArgoCDAdapter())
register_adapter(AnsibleControllerAdapter())
