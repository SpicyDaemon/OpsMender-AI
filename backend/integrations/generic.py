"""Reference HTTP integration adapter used by the shared foundation."""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx

from backend.db.models import IntegrationConnector
from backend.integrations.addresses import address_origin
from backend.integrations.base import (
    IntegrationAdapter,
    IntegrationCapability,
    IntegrationResult,
)
from backend.integrations.http import (
    connector_http_client,
    default_http_client,
    validate_path,
)
from backend.integrations.registry import register_adapter


def request_headers(
    connector: IntegrationConnector, auth: dict[str, Any]
) -> dict[str, Any]:
    """The connector's own request headers: the encrypted ones, or, for a
    connector saved before they were credentials, its ``headers`` setting
    (M1-193). The encrypted ones win when both exist."""
    value = auth.get("headers")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    if isinstance(value, dict) and value:
        return value
    legacy = (connector.config or {}).get("headers")
    return legacy if isinstance(legacy, dict) else {}


class GenericHTTPAdapter(IntegrationAdapter):
    kind = "custom"
    capabilities = (
        IntegrationCapability(
            action="test_connection",
            description="Probe the configured HTTP endpoint.",
            classification="safe",
        ),
    )

    def __init__(
        self,
        *,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._http_client_factory = http_client_factory or (
            lambda: default_http_client(timeout=10)
        )

    @staticmethod
    def _headers(
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> dict[str, str]:
        headers = {
            str(key): str(value)
            for key, value in request_headers(connector, auth).items()
        }
        if connector.auth_type in {"pat", "oauth"}:
            token = auth.get("token") or auth.get("access_token")
            if token:
                headers["Authorization"] = f"Bearer {token}"
        elif connector.auth_type == "api_key":
            token = auth.get("api_key") or auth.get("token")
            if token:
                header = str(auth.get("header") or "X-API-Key")
                headers[header] = str(token)
        return headers

    async def test_connection(
        self,
        connector: IntegrationConnector,
        auth: dict[str, Any],
    ) -> IntegrationResult:
        if not connector.base_url:
            return IntegrationResult.failure("Base URL is required")
        config = connector.config or {}
        path = str(config.get("health_path") or "")
        path_only = path.split("?", 1)[0].split("#", 1)[0]
        if path_only:
            validate_path(path_only, "health_path", allow_slash=True)
        url = connector.base_url.rstrip("/") + (f"/{path.lstrip('/')}" if path else "")
        # The path and query can hold a token: a message names the server
        # only (M1-193).
        origin = address_origin(connector.base_url)
        expected_status = config.get("expected_status")
        if expected_status not in (None, ""):
            try:
                expected_status = int(str(expected_status))
            except ValueError:
                expected_status = 0
            if not 200 <= expected_status <= 299:
                return IntegrationResult.failure(
                    "Expected status must be from 200 to 299: a redirect is "
                    "refused and an error does not prove the connection."
                )
        else:
            expected_status = None
        expected_text = str(config.get("expected_text") or "")
        expected_key = str(config.get("expected_json_key") or "").strip()
        request_auth = None
        if connector.auth_type == "basic":
            request_auth = httpx.BasicAuth(
                str(auth.get("username") or ""),
                str(auth.get("password") or ""),
            )
        async with connector_http_client(self._http_client_factory()) as client:
            response = await client.get(
                url,
                headers=self._headers(connector, auth),
                auth=request_auth,
            )
        status = response.status_code
        if expected_status is not None and status != expected_status:
            return IntegrationResult.failure(
                f"HTTP {status} from {origin}; Test expects HTTP {expected_status}."
            )
        if not 200 <= status <= 299:
            return IntegrationResult.failure(
                f"HTTP {status} from {origin}; Test needs a 2xx answer."
            )
        if expected_text and expected_text not in response.text:
            return IntegrationResult.failure(
                f"The base URL {origin} answered HTTP {status} without the "
                "expected text: a proxy or a sign-in page may stand in front "
                "of the service."
            )
        if expected_key:
            try:
                body = response.json()
            except ValueError:
                body = None
            if not isinstance(body, dict) or expected_key not in body:
                return IntegrationResult.failure(
                    f"The base URL {origin} answered HTTP {status} without a "
                    f"JSON object with the key {expected_key[:80]!r}: a proxy "
                    "or a sign-in page may stand in front of the service."
                )
        if expected_text or expected_key:
            detail = f"HTTP {status} from {origin} with the expected answer."
        else:
            detail = (
                f"HTTP {status} from {origin}. Only the status was checked: "
                "set an expected text or JSON key to check the answer too."
            )
        return IntegrationResult.success(detail=detail, status_code=status)


register_adapter(GenericHTTPAdapter())
