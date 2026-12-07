"""Kubernetes API context and remediation adapter."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import httpx

from backend.db.models import IntegrationConnector
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
    listed,
    unpinned,
)
from backend.integrations.http import (
    connector_http_client,
    default_http_client,
    path_segment,
    required,
    response_error,
)
from backend.integrations.probe import probe
from backend.integrations.registry import register_adapter


# A namespace, pod or deployment name is a DNS name (lowercase letters,
# digits, '-' and '.', starting and ending with a letter or digit): nothing
# else can be one, and no such name can change the path it is put into
# (M1-147).
_DNS_LABEL = r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?"
_DNS_SUBDOMAIN = rf"{_DNS_LABEL}(?:\.{_DNS_LABEL})*"


def _object_name(value: Any, name: str) -> str:
    """A Kubernetes object name as a URL path segment."""
    text = path_segment(value, name)
    pattern = _DNS_LABEL if name == "namespace" else _DNS_SUBDOMAIN
    limit = 63 if name == "namespace" else 253
    if len(text) > limit or not re.fullmatch(pattern, text):
        shown = str(value).strip()
        shown = shown if len(shown) <= 80 else shown[:80] + "..."
        characters = (
            "lowercase letters, digits and '-'"
            if name == "namespace"
            else ("lowercase letters, digits, '-' and '.'")
        )
        raise ValueError(
            f"{name} must be a Kubernetes name ({characters}), "
            f"such as 'ratings-v1', not {shown!r}."
        )
    return text


# Controllers that create a new pod when one of theirs is deleted. A Job's
# pod (a finished Job makes no new one), a bare pod or a pod of another kind
# of owner is not replaced (M1-152). Each in its own API group, so an
# operator's kind of the same name in another group is not taken for it
# (M1-202): ``apps``, and ``extensions`` where ReplicaSet and DaemonSet were
# served before; a leading ``/`` names the core group (``apiVersion: v1``).
_REPLACING_CONTROLLERS = frozenset(
    {
        "apps/ReplicaSet",
        "apps/StatefulSet",
        "apps/DaemonSet",
        "extensions/ReplicaSet",
        "extensions/DaemonSet",
        "/ReplicationController",
    }
)


# Request headers that never prove who calls (M1-191): content negotiation,
# the impersonation headers, which act only for a caller already
# authenticated, and an authenticating proxy's group and extra headers,
# which describe the user its username header names. Any other header with
# a value may be a credential: Authorization, the username header an
# authenticating proxy reads (X-Remote-User by default, any name an admin
# configures), or whatever a proxy in front of the API server checks.
_NO_CREDENTIAL_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "accept-language",
        "content-type",
        "user-agent",
        "x-remote-group",
    }
)
_NO_CREDENTIAL_PREFIXES = ("impersonate-", "x-remote-extra-")


def _carries_a_credential(headers: dict[str, str]) -> bool:
    """Whether a request header with a value may prove who calls."""
    return any(
        value.strip()
        and name.lower() not in _NO_CREDENTIAL_HEADERS
        and not name.lower().startswith(_NO_CREDENTIAL_PREFIXES)
        for name, value in headers.items()
    )


def _replaces(owner: dict[str, Any], names: set[str]) -> bool:
    """Whether a listed name covers an owner reference. ``Kind`` matches
    the kind in any API group, as the setting always did; ``group/Kind``
    (``postgresql.cnpg.io/Cluster``) matches only that kind of that group,
    read from the owner's ``apiVersion`` (M1-192)."""
    kind = str(owner.get("kind") or "")
    api_version = str(owner.get("apiVersion") or "")
    group = api_version.rpartition("/")[0].lower()  # "" for the core "v1"
    for name in names:
        wanted_group, _, wanted_kind = name.rpartition("/")
        if wanted_kind != kind:
            continue
        if "/" not in name or wanted_group.strip().lower() == group:
            return True
    return False


def _grace_period(value: Any) -> int | None:
    """A grace period OpsMender sends, or ``None`` to leave the pod's own.
    Zero (or less) is a force delete: the pod object is removed at once,
    without waiting for the kubelet to stop its containers, so a
    StatefulSet can start the replacement while the old one still writes
    (M1-192). Refused; delete it outside OpsMender if that is intended."""
    if value is None:
        return None
    seconds = int(value)
    if seconds < 1:
        raise ValueError(
            f"grace_period_seconds {seconds} is a force delete, which skips "
            "graceful termination and can corrupt a stateful workload; "
            "OpsMender sends 1 or more, or leave it out to use the pod's own "
            "terminationGracePeriodSeconds."
        )
    return seconds


class KubernetesAdapter(IntegrationAdapter):
    kind = "kubernetes"
    argument_fallbacks = {"namespace": "default"}
    capabilities = (
        IntegrationCapability("test_connection", "Validate Kubernetes API access."),
        IntegrationCapability("list_pods", "List pods in a namespace."),
        IntegrationCapability("get_pod", "Read one pod and its status."),
        IntegrationCapability("get_pod_logs", "Read recent pod logs."),
        IntegrationCapability("list_events", "List namespace events."),
        IntegrationCapability("list_deployments", "List deployments."),
        IntegrationCapability("get_deployment", "Read deployment status."),
        IntegrationCapability(
            "restart_deployment",
            "Trigger a deployment rollout restart. A paused deployment is refused.",
            classification="caution",
            mutating=True,
            always_requires_approval=True,
        ),
        IntegrationCapability(
            "delete_pod",
            "Delete a pod so its controller replaces it. A pod that no "
            "ReplicaSet, StatefulSet, DaemonSet or ReplicationController "
            "owns is refused, and so is a grace period of 0 (a force delete).",
            classification="destructive",
            mutating=True,
            always_requires_approval=True,
        ),
    )

    def __init__(self, *, http_client_factory=None):
        self._factory = http_client_factory

    @staticmethod
    def _base(connector: IntegrationConnector) -> str:
        return required(connector.base_url, "base_url").rstrip("/")

    @staticmethod
    def _namespace(connector: IntegrationConnector, namespace: str | None) -> str:
        return required(
            namespace or connector.config.get("namespace") or "default",
            "namespace",
        )

    @staticmethod
    def _headers(
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> dict[str, str]:
        headers = {
            str(key): str(value) for key, value in (auth.get("headers") or {}).items()
        }
        token = auth.get("token") or auth.get("access_token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _client(
        self,
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> httpx.AsyncClient:
        # The shared builder applies "Verify TLS" and the CA certificate.
        return (self._factory or default_http_client)()

    async def _request(self, connector, auth, method, path, **kwargs):
        headers = self._headers(connector, auth)
        headers.update(kwargs.pop("headers", {}))
        async with connector_http_client(self._client(connector, auth)) as client:
            response = await client.request(
                method,
                f"{self._base(connector)}{path}",
                headers=headers,
                **kwargs,
            )
        return (
            (None, response_error("Kubernetes", response))
            if response.status_code >= 400
            else (response, None)
        )

    async def test_connection(self, connector, auth):
        # The API server's version is readable without a credential, so it
        # proves nothing: require one and list a pod of the namespace the
        # connector works in (M1-151).
        if not _carries_a_credential(self._headers(connector, auth)):
            return IntegrationResult.failure(
                "Kubernetes needs a credential: a bearer token, or request "
                "headers that carry one (an Authorization header, or the "
                "header an authenticating proxy in front of the API server "
                "reads). Accept, Content-Type, User-Agent, impersonation "
                "headers and an authenticating proxy's group and extra "
                "headers carry none."
            )
        namespace = self._namespace(connector, None)
        _, failure = await probe(
            "Kubernetes",
            self._request(
                connector,
                auth,
                "GET",
                f"/api/v1/namespaces/{_object_name(namespace, 'namespace')}/pods",
                params={"limit": 1},
            ),
            expect="items",
            scope=f"namespace '{namespace}'",
        )
        return failure or IntegrationResult.success(
            detail=f"Kubernetes accepted the credential for namespace {namespace}."
        )

    async def list_pods(
        self,
        connector,
        auth,
        namespace: str | None = None,
        label_selector: str | None = None,
        field_selector: str | None = None,
        limit: int = 100,
    ):
        namespace = self._namespace(connector, namespace)
        params: dict[str, Any] = {"limit": min(max(int(limit), 1), 500)}
        if label_selector:
            params["labelSelector"] = label_selector
        if field_selector:
            params["fieldSelector"] = field_selector
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/api/v1/namespaces/{_object_name(namespace, 'namespace')}/pods",
            params=params,
        )
        return failure or IntegrationResult.success(
            pods=response.json().get("items", [])
        )

    async def get_pod(self, connector, auth, pod: str, namespace: str | None = None):
        namespace = self._namespace(connector, namespace)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/api/v1/namespaces/{_object_name(namespace, 'namespace')}/pods/"
            f"{_object_name(pod, 'pod')}",
        )
        return failure or IntegrationResult.success(pod=response.json())

    async def get_pod_logs(
        self,
        connector,
        auth,
        pod: str,
        namespace: str | None = None,
        container: str | None = None,
        tail_lines: int = 200,
        previous: bool = False,
        timestamps: bool = True,
    ):
        namespace = self._namespace(connector, namespace)
        params: dict[str, Any] = {
            "tailLines": min(max(int(tail_lines), 1), 5000),
            "previous": str(bool(previous)).lower(),
            "timestamps": str(bool(timestamps)).lower(),
        }
        if container:
            params["container"] = container
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/api/v1/namespaces/{_object_name(namespace, 'namespace')}/pods/"
            f"{_object_name(pod, 'pod')}/log",
            params=params,
        )
        return failure or IntegrationResult.success(
            logs=response.text,
            pod=pod,
            namespace=namespace,
        )

    async def list_events(
        self,
        connector,
        auth,
        namespace: str | None = None,
        field_selector: str | None = None,
        limit: int = 100,
    ):
        namespace = self._namespace(connector, namespace)
        params: dict[str, Any] = {"limit": min(max(int(limit), 1), 500)}
        if field_selector:
            params["fieldSelector"] = field_selector
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/api/v1/namespaces/{_object_name(namespace, 'namespace')}/events",
            params=params,
        )
        return failure or IntegrationResult.success(
            events=response.json().get("items", [])
        )

    async def list_deployments(
        self,
        connector,
        auth,
        namespace: str | None = None,
        label_selector: str | None = None,
        limit: int = 100,
    ):
        namespace = self._namespace(connector, namespace)
        params: dict[str, Any] = {"limit": min(max(int(limit), 1), 500)}
        if label_selector:
            params["labelSelector"] = label_selector
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/apis/apps/v1/namespaces/{_object_name(namespace, 'namespace')}/deployments",
            params=params,
        )
        return failure or IntegrationResult.success(
            deployments=response.json().get("items", [])
        )

    async def get_deployment(
        self, connector, auth, deployment: str, namespace: str | None = None
    ):
        namespace = self._namespace(connector, namespace)
        response, failure = await self._request(
            connector,
            auth,
            "GET",
            f"/apis/apps/v1/namespaces/{_object_name(namespace, 'namespace')}/deployments/"
            f"{_object_name(deployment, 'deployment')}",
        )
        return failure or IntegrationResult.success(deployment=response.json())

    async def restart_deployment(
        self,
        connector,
        auth,
        deployment: str,
        namespace: str | None = None,
        uid: str | None = None,
    ):
        if not uid:
            return unpinned("kubernetes.restart_deployment", "deployment UID")
        namespace = self._namespace(connector, namespace)
        # Read again just before the restart: a deployment paused or
        # recreated since the approval is not restarted (M1-192). The patch
        # also carries the UID, which the API server is expected to refuse
        # for another object under the name, with 409 or 422; which one is
        # not confirmed. A 409 is not expected from a concurrent write (the
        # server applies a patch again on its own), but if one comes the
        # deployment is read and checked once more and the patch sent once
        # more; a second 409 fails the call. Not caught: a pause made in the
        # moment between the read and the patch.
        recreated = (
            f"The deployment '{deployment}' is now another object, not the one "
            "approved; it was not restarted. Ask for the restart again."
        )
        for _ in range(2):
            metadata, failure = await self._restartable(
                connector, auth, deployment, namespace
            )
            if failure:
                return failure
            if metadata.get("uid") != uid:
                return IntegrationResult.failure(
                    f"{recreated} (UID now {str(metadata.get('uid'))[:40]})"
                )
            restarted_at = datetime.now(timezone.utc).isoformat()
            response, failure = await self._request(
                connector,
                auth,
                "PATCH",
                f"/apis/apps/v1/namespaces/{_object_name(namespace, 'namespace')}/deployments/"
                f"{_object_name(deployment, 'deployment')}",
                headers={"Content-Type": "application/strategic-merge-patch+json"},
                json={
                    "metadata": {"uid": uid},
                    "spec": {
                        "template": {
                            "metadata": {
                                "annotations": {
                                    "opsmender.io/restartedAt": restarted_at
                                }
                            }
                        }
                    },
                },
            )
            if failure is None:
                return IntegrationResult.success(
                    deployment=response.json(), restarted_at=restarted_at
                )
            error = failure.error or ""
            if error.startswith("Kubernetes HTTP 422") and "uid" in error.lower():
                return IntegrationResult.failure(f"{recreated} ({error[:200]})")
            if not error.startswith("Kubernetes HTTP 409"):
                return failure
        return IntegrationResult.failure(
            f"The deployment '{deployment}' kept changing while OpsMender "
            "restarted it (Kubernetes answered 409 twice); it was not "
            "restarted. Ask for the restart again."
        )

    async def pin_restart_deployment(
        self, connector, auth, deployment: str, namespace: str | None = None, **_: Any
    ):
        """The deployment's UID, read before the approval; a paused one is
        refused, so nobody approves a restart that rolls nothing out
        (M1-192)."""
        namespace = self._namespace(connector, namespace)
        metadata, failure = await self._restartable(
            connector, auth, deployment, namespace
        )
        return failure or IntegrationResult.success(
            namespace=namespace,
            uid=required(metadata.get("uid"), "deployment UID"),
        )

    async def _restartable(self, connector, auth, deployment, namespace):
        """The deployment's metadata, or why a restart would do nothing."""
        found = await self.get_deployment(connector, auth, deployment, namespace)
        if not found.ok:
            return None, found
        body = found.data.get("deployment") or {}
        if (body.get("spec") or {}).get("paused") is True:
            return None, IntegrationResult.failure(
                f"The deployment '{deployment}' is paused (spec.paused), so a "
                "restart would roll nothing out; it was not restarted. Resume "
                "the rollout first."
            )
        return body.get("metadata") or {}, None

    async def delete_pod(
        self,
        connector,
        auth,
        pod: str,
        namespace: str | None = None,
        grace_period_seconds: int | None = None,
        uid: str | None = None,
    ):
        if not uid:
            return unpinned("kubernetes.delete_pod", "pod UID")
        if grace_period_seconds is None:
            # A request asked before M1-192 has none: left out, the pod's own
            # would apply, and a pod whose own is 0 would be force deleted.
            return unpinned("kubernetes.delete_pod", "grace period")
        namespace = self._namespace(connector, namespace)
        params = {"gracePeriodSeconds": _grace_period(grace_period_seconds)}
        # The UID precondition makes the API server refuse (409) to delete
        # another pod that has since taken this name.
        response, failure = await self._request(
            connector,
            auth,
            "DELETE",
            f"/api/v1/namespaces/{_object_name(namespace, 'namespace')}/pods/"
            f"{_object_name(pod, 'pod')}",
            params=params,
            json={
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {"uid": uid},
            },
        )
        return failure or IntegrationResult.success(deletion=response.json())

    async def pin_delete_pod(
        self,
        connector,
        auth,
        pod: str,
        namespace: str | None = None,
        grace_period_seconds: int | None = None,
        **_: Any,
    ):
        """The pod's UID, read before the approval (M1-152). A pod whose
        controller is not known to replace it is refused: a bare pod or a
        finished Job's pod is gone for good once deleted. An admin names
        other owner kinds that replace their pods (an operator's own) in
        the connector's Owners that replace their pods setting, as ``Kind``
        or ``group/Kind``. The approval shows the grace period the delete
        uses: the one given, else the pod's own (M1-192)."""
        _grace_period(grace_period_seconds)
        namespace = self._namespace(connector, namespace)
        found = await self.get_pod(connector, auth, pod, namespace)
        if not found.ok:
            return found
        body = found.data.get("pod") or {}
        metadata = body.get("metadata") or {}
        controller = next(
            (
                owner
                for owner in metadata.get("ownerReferences") or []
                if isinstance(owner, dict) and owner.get("controller")
            ),
            None,
        )
        kind = (controller or {}).get("kind")
        if not kind:
            return IntegrationResult.failure(
                f"The pod '{pod}' has no controller, so nothing will replace "
                "it: deleting it removes it for good. Delete it outside "
                "OpsMender if that is intended."
            )
        replacing = _REPLACING_CONTROLLERS | listed(
            connector.config.get("replacing_owner_kinds")
        )
        if not _replaces(controller, replacing):
            group = str(controller.get("apiVersion") or "").rpartition("/")[0]
            named = f"{group}/{kind}" if group else kind
            return IntegrationResult.failure(
                f"The pod '{pod}' is owned by the {kind} "
                f"'{controller.get('name')}', and OpsMender does not know "
                f"whether the kind {named} replaces a deleted pod. If it does, "
                f"an admin can add {named} to the connector's Owners that "
                "replace their pods."
            )
        pinned: dict[str, Any] = {
            "namespace": namespace,
            "uid": required(metadata.get("uid"), "pod UID"),
        }
        own = (body.get("spec") or {}).get("terminationGracePeriodSeconds")
        if grace_period_seconds is None:
            if own is None:
                return IntegrationResult.failure(
                    f"The pod '{pod}' did not report its "
                    "terminationGracePeriodSeconds. Give grace_period_seconds "
                    "of 1 or more."
                )
            if int(own) < 1:
                return IntegrationResult.failure(
                    f"The pod '{pod}' has a terminationGracePeriodSeconds of "
                    f"{int(own)}, so deleting it is a force delete. Give "
                    "grace_period_seconds of 1 or more."
                )
            pinned["grace_period_seconds"] = int(own)
        return IntegrationResult.success(**pinned)


register_adapter(KubernetesAdapter())
