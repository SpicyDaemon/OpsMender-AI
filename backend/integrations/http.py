"""Small HTTP helpers shared by native integration adapters."""

from __future__ import annotations

import asyncio
import contextlib
import re
import socket
import ssl
from contextvars import ContextVar
from typing import Any, Callable, Iterator
from urllib.parse import quote, unquote, urlparse

import httpcore
import httpx

from backend.integrations.addresses import blocked_address, check_url
from backend.integrations.base import IntegrationResult

HttpClientFactory = Callable[[], httpx.AsyncClient]

# The connector a call is made for, set by ``IntegrationAdapter.invoke``.
# Adapters are shared by every connector of their kind, so the builder
# reads the connector's own settings from here rather than from them.
_CONNECTOR: ContextVar[tuple[Any, dict[str, Any]] | None] = ContextVar(
    "integration_connector", default=None
)


@contextlib.contextmanager
def connector_scope(connector: Any, auth: dict[str, Any]) -> Iterator[None]:
    token = _CONNECTOR.set((connector, auth))
    try:
        yield
    finally:
        _CONNECTOR.reset(token)


def certificate_context(ca_cert: Any) -> ssl.SSLContext:
    """The trust store every connector uses plus one connector's
    certificate authority."""
    context = httpx.create_ssl_context()
    try:
        context.load_verify_locations(cadata=str(ca_cert))
    except (ssl.SSLError, ValueError) as exc:
        raise ValueError(
            "The connector's CA certificate is not a PEM certificate "
            "(-----BEGIN CERTIFICATE----- ...)."
        ) from exc
    return context


def connector_verify(connector: Any, auth: dict[str, Any]) -> bool | ssl.SSLContext:
    """How one connector's TLS certificate is checked (M1-157).

    Its own certificate authority when it has one, for that connector
    only; verification is off only where the kind offers that setting and
    it is set (Kubernetes' "Verify TLS").
    """
    from backend.integrations.registry import config_fields, config_flag

    offered = any(field.name == "verify_tls" for field in config_fields(connector.kind))
    if offered and not config_flag(connector.config, "verify_tls", True):
        return False
    auth = auth or {}
    ca_cert = str(auth.get("ca_cert") or "").strip()
    return certificate_context(ca_cert) if ca_cert else True


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class _AddressGuard(httpcore.AsyncNetworkBackend):
    """Resolve a host once, refuse a forbidden address, and connect to the
    address that was checked, so a name cannot resolve to another address
    between the check and the connection."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = await _resolve(host, port)
        refused = [address for address in addresses if blocked_address(address)]
        if refused:
            raise ValueError(
                f"Connector address refused: {host} resolves to {refused[0]}, "
                "a link-local or cloud metadata address. OpsMender does not "
                "connect connectors there."
            )
        error: Exception = httpcore.ConnectError(f"{host} has no address")
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
        raise error

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> Any:
        raise ValueError("Connectors do not connect to local sockets.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def default_http_client(
    *, timeout: float = 20, verify: bool | ssl.SSLContext | None = None
) -> httpx.AsyncClient:
    """The one builder of a connector's HTTP client.

    Uses the certificate settings of the connector the call is made for,
    and checks every address it connects to. A proxy set in the
    environment still applies; past a proxy, the proxy resolves the name.
    """
    if verify is None:
        current = _CONNECTOR.get()
        verify = True if current is None else connector_verify(*current)
    client = httpx.AsyncClient(timeout=timeout, verify=verify, follow_redirects=False)
    pool = getattr(getattr(client, "_transport", None), "_pool", None)
    backend = getattr(pool, "_network_backend", None)
    if backend is None:
        # Fail closed: an HTTP library that no longer has this shape must
        # not quietly skip the address check.
        raise RuntimeError("The connector address check could not be applied.")
    pool._network_backend = _AddressGuard(backend)  # type: ignore[union-attr]
    return client


def connector_http_client(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """Apply the redirect and address policy even when the caller supplies
    the client."""
    client.follow_redirects = False
    client.event_hooks["request"].insert(0, _check_request)
    client.event_hooks["response"].insert(0, _reject_redirect)
    return client


async def _check_request(request: httpx.Request) -> None:
    check_url(str(request.url), "The connector address")


async def _reject_redirect(response: httpx.Response) -> None:
    if not response.is_redirect:
        return
    location = response.headers.get("Location")
    destination = ""
    if location and len(location) <= 2048:
        try:
            target = response.request.url.join(location)
            if target.scheme in {"http", "https"} and target.host:
                # Display only the origin. Every other component can hold secrets.
                destination = f" to {target.scheme}://{target.netloc.decode('ascii')}"
        except (ValueError, httpx.InvalidURL):
            pass
    raise ValueError(
        f"Connector received HTTP {response.status_code} redirect{destination}. "
        "Set the connector base URL to the provider's direct API address."
    )


def api_base(address: str, suffix: str, marker: str | None = None) -> str:
    """An instance address with its API path appended unless it is there.

    A self-hosted instance can live under a sub-path
    (``https://host/gitlab``), so the API path is added to any path that
    does not already end with it (or hold ``marker``), not only to a bare
    host.
    """
    root = address.rstrip("/")
    path = urlparse(root).path + "/"
    if path.endswith(suffix + "/") or (marker and marker in path):
        return root
    return root + suffix


def required(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} is required")
    return text


_DIGITS = re.compile(r"[0-9]+")


def _refused(name: str, text: str) -> ValueError:
    shown = text if len(text) <= 80 else text[:80] + "..."
    return ValueError(
        f"{name} cannot be {shown!r}: use a valid path with no traversal, "
        "unexpected separators or control characters."
    )


def _has_controls(text: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in text)


def _path_text(value: Any, name: str) -> str:
    if _has_controls(str(value)):
        raise _refused(name, str(value))
    return required(value, name)


def _unsafe(text: str, *, allow_slash: bool = False) -> bool:
    """Recognize traversal through decoding and path-parameter stripping."""
    for _ in range(4):
        if "\\" in text or ("/" in text and not allow_slash) or _has_controls(text):
            return True
        if any(
            part.partition(";")[0].strip() in {".", ".."} for part in text.split("/")
        ):
            return True
        decoded = unquote(text)
        if decoded == text:
            return False
        text = decoded
    # Bound the work on heavily nested input. Normal paths stabilize sooner.
    return True


def validate_path(value: Any, name: str, *, allow_slash: bool = False) -> str:
    """Check a path before constructing a provider URL."""
    text = _path_text(value, name)
    if _unsafe(text, allow_slash=allow_slash):
        raise _refused(name, text)
    return text


def path_segment(value: Any, name: str, *, allow_slash: bool = False) -> str:
    """One URL path segment made from a caller's value (M1-147).

    Percent-encode separators and reject dot segments. The HTTP client can
    fold a bare dot segment before sending the request, which turned
    "delete the pod named ." into "delete every pod of the namespace".
    """
    return quote(validate_path(value, name, allow_slash=allow_slash), safe="")


def path_parts(value: Any, name: str = "value") -> list[str]:
    """The encoded segments of a path of several parts: a file path, a
    branch name, a job inside folders.

    Empty parts and ``.`` parts are dropped, since neither can move the
    path; a ``..`` part is refused, and so is a value with nothing else.
    Each part is encoded as it stands, spaces included, so the value can
    go deeper but never back up or sideways.
    """
    text = str(value or "")
    if not text.strip():
        raise ValueError(f"{name} is required")
    parts = [part for part in text.split("/") if part not in {"", "."}]
    if not parts or any(_unsafe(part) for part in parts):
        raise _refused(name, text)
    return [quote(part, safe="") for part in parts]


def path_value(value: Any, name: str = "value") -> str:
    """A path of several segments as one string (see ``path_parts``)."""
    return "/".join(path_parts(value, name))


def numeric_id(value: Any, name: str = "id") -> str:
    """A provider's numeric identifier as a path segment.

    A ticket, task or page id is digits; a word in its place would reach a
    sibling route of the same API (``tickets/recent``, ``tickets/update_many``).
    """
    text = _path_text(value, name)
    if not _DIGITS.fullmatch(text):
        raise ValueError(f"{name} must be a number, not {text[:80]!r}.")
    return text


# OpenSSL's verification results that have their own remedy.
_CERT_WRONG_NAME = {62, 64}  # host name or IP address mismatch
_CERT_WRONG_TIME = {9, 10}  # not yet valid, expired
_CERT_UNTRUSTED = {18, 19, 20, 21}  # self-signed, or no known issuer


def untrusted_certificate(
    provider: str, exc: BaseException
) -> IntegrationResult | None:
    """A readable result when a provider's certificate fails verification.

    Verification stays on. The failure otherwise surfaces as raw OpenSSL
    text that says nothing about what to change, and the three common
    causes need three different changes.
    """
    verify: ssl.SSLCertVerificationError | None = None
    cause: BaseException | None = exc
    for _ in range(8):
        if cause is None:
            break
        if isinstance(cause, ssl.SSLCertVerificationError):
            verify = cause
            break
        cause = cause.__cause__ or cause.__context__
    if verify is None and "CERTIFICATE_VERIFY_FAILED" not in str(exc):
        return None
    code = getattr(verify, "verify_code", None)
    reason = " ".join(str(getattr(verify, "verify_message", "") or "").split())
    kept = " Certificate verification stays on for this connector."
    if code in _CERT_WRONG_NAME:
        return IntegrationResult.failure(
            f"{provider}'s TLS certificate was issued for another name than "
            "the one in the base URL. Use a name the certificate lists, or "
            f"give the server a certificate for this one.{kept}"
        )
    if code in _CERT_WRONG_TIME:
        return IntegrationResult.failure(
            f"{provider}'s TLS certificate has expired or is not valid yet. "
            f"Renew it on the server.{kept}"
        )
    if code is None or code in _CERT_UNTRUSTED:
        return IntegrationResult.failure(
            f"{provider}'s TLS certificate is not trusted by OpsMender: it is "
            "self-signed or issued by a private certificate authority. Give "
            "the server a certificate from a trusted authority, or paste "
            "your authority's certificate (or the server's own certificate "
            "when it is self-signed) into this connector's CA certificate "
            f"field.{kept}"
        )
    return IntegrationResult.failure(
        f"OpsMender could not verify {provider}'s TLS certificate"
        + (f": {reason[:160]}" if reason else "")
        + f".{kept}"
    )


# A provider's own words in an error are kept short: they go to the
# operator, the model and the audit log, and the provider chooses them.
_ERROR_DETAIL_LIMIT = 300


def response_error(provider: str, response: httpx.Response) -> IntegrationResult:
    detail = None
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = (
                body.get("message")
                or body.get("error")
                or body.get("error_description")
                or body.get("errorMessages")
            )
            errors = body.get("errors")
            if not detail and isinstance(errors, list):
                # The shape of Confluence's v2 API and of several others:
                # a list of objects with a title, a detail or a message.
                detail = [
                    item.get("title") or item.get("detail") or item.get("message")
                    for item in errors[:3]
                    if isinstance(item, dict)
                ]
                detail = [item for item in detail if item]
    except ValueError:
        pass
    if isinstance(detail, list):
        detail = "; ".join(str(item) for item in detail)
    if detail:
        detail = " ".join(str(detail).split())
        if len(detail) > _ERROR_DETAIL_LIMIT:
            detail = detail[:_ERROR_DETAIL_LIMIT].rstrip() + "..."
    return IntegrationResult.failure(
        f"{provider} HTTP {response.status_code}" + (f": {detail}" if detail else "")
    )
