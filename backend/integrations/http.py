"""Small HTTP helpers shared by native integration adapters."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import re
import socket
import ssl
import urllib.request
from contextvars import ContextVar
from typing import Any, Callable, Iterator
from urllib.parse import quote, unquote, urlparse

import httpcore
import httpx

from backend.integrations.addresses import address_origin, blocked_address, check_url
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


# The status of every answer the provider gave to one real call, in order,
# for the caller that asked to see them (M1-190).
_ANSWERS: ContextVar[list[int] | None] = ContextVar("integration_answers", default=None)


@contextlib.contextmanager
def provider_answers() -> Iterator[list[int]]:
    """Collect the HTTP status of each answer to the calls made inside it."""
    answers: list[int] = []
    token = _ANSWERS.set(answers)
    try:
        yield answers
    finally:
        _ANSWERS.reset(token)


async def _note_answer(response: httpx.Response) -> None:
    answers = _ANSWERS.get()
    if answers is not None:
        answers.append(response.status_code)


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


_DEFAULT_PORTS = {"http": 80, "https": 443}

# A name that does not resolve in this long is refused, so a slow resolver
# cannot hold a call past its connect timeout.
RESOLVE_TIMEOUT_SECONDS = 10.0


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def _checked_addresses(
    host: str, port: int, timeout: float | None, *, required: bool = True
) -> list[str]:
    """The addresses a host resolves to, refused when any is link-local or
    a cloud metadata address.

    When the lookup fails and ``required`` is false (a proxy will resolve
    the name), nothing is refused here and an empty list is returned.
    """
    limit = min(timeout or RESOLVE_TIMEOUT_SECONDS, RESOLVE_TIMEOUT_SECONDS)
    try:
        addresses = await asyncio.wait_for(_resolve(host, port), limit)
    except (OSError, asyncio.TimeoutError) as exc:
        if not required:
            return []
        reason = (
            f"did not resolve within {limit:g} seconds"
            if isinstance(exc, asyncio.TimeoutError)
            else "could not be resolved"
        )
        raise httpcore.ConnectError(
            f"The connector address {host} {reason}. Check the base URL and "
            "the OpsMender server's DNS."
        ) from exc
    refused = [address for address in addresses if blocked_address(address)]
    if refused:
        raise ValueError(
            f"Connector address refused: {host} resolves to {refused[0]}, "
            "a link-local or cloud metadata address. OpsMender does not "
            "connect connectors there."
        )
    return addresses


class _AddressGuard(httpcore.AsyncNetworkBackend):
    """Resolve a host once, refuse a forbidden address, and connect to the
    address that was checked, so a name cannot resolve to another address
    between the check and the connection. TLS still checks the certificate
    against the host name, which the connection keeps."""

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
        addresses = await _checked_addresses(host, port, timeout)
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


# httpcore's errors as httpx's, so adapters and callers see the same
# exceptions as from httpx's own transport.
_ERRORS: tuple[tuple[type[Exception], type[httpx.HTTPError]], ...] = (
    (httpcore.ConnectTimeout, httpx.ConnectTimeout),
    (httpcore.ReadTimeout, httpx.ReadTimeout),
    (httpcore.WriteTimeout, httpx.WriteTimeout),
    (httpcore.PoolTimeout, httpx.PoolTimeout),
    (httpcore.ConnectError, httpx.ConnectError),
    (httpcore.ReadError, httpx.ReadError),
    (httpcore.WriteError, httpx.WriteError),
    (httpcore.ProxyError, httpx.ProxyError),
    (httpcore.UnsupportedProtocol, httpx.UnsupportedProtocol),
    (httpcore.RemoteProtocolError, httpx.RemoteProtocolError),
    (httpcore.LocalProtocolError, httpx.LocalProtocolError),
)


@contextlib.contextmanager
def _httpx_errors() -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        for source, target in _ERRORS:
            if isinstance(exc, source):
                raise target(str(exc)) from exc
        raise


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream: Any) -> None:
        self._stream = stream

    async def __aiter__(self):  # type: ignore[override]
        with _httpx_errors():
            async for part in self._stream:
                yield part

    async def aclose(self) -> None:
        if hasattr(self._stream, "aclose"):
            with _httpx_errors():
                await self._stream.aclose()


def _proxy_mounts() -> dict[str, str | None]:
    """The proxy for each address pattern, built exactly as httpx builds it
    for a client (``httpx._utils.get_environment_proxies``), so connector
    calls use the same outbound proxy, or none, as every other outbound
    call: the environment (``HTTP_PROXY``, ``HTTPS_PROXY``, ``ALL_PROXY``,
    ``NO_PROXY``) or, on macOS and Windows, the system proxy settings."""
    info = urllib.request.getproxies()
    mounts: dict[str, str | None] = {}
    for scheme in ("http", "https", "all"):
        if info.get(scheme):
            proxy = info[scheme]
            mounts[f"{scheme}://"] = proxy if "://" in proxy else f"http://{proxy}"
    for entry in (part.strip() for part in info.get("no", "").split(",")):
        if entry == "*":
            return {}
        if not entry:
            continue
        if "://" in entry:
            mounts[entry] = None
        elif _ip_text(entry, ipaddress.IPv4Address):
            mounts[f"all://{entry}"] = None
        elif _ip_text(entry, ipaddress.IPv6Address):
            mounts[f"all://[{entry}]"] = None
        elif entry.lower() == "localhost":
            mounts[f"all://{entry}"] = None
        else:
            mounts[f"all://*{entry}"] = None
    return mounts


def _ip_text(text: str, kind: type) -> bool:
    try:
        kind(text.split("/")[0])
    except ValueError:
        return False
    return True


def _pattern(key: str) -> tuple[tuple[int, int, int], Callable[[httpx.URL], bool]]:
    """httpx's ``URLPattern`` for one mount key: its priority and its test."""
    pattern = httpx.URL(key)
    scheme = "" if pattern.scheme == "all" else pattern.scheme
    host = "" if pattern.host == "*" else pattern.host
    port = pattern.port
    if not host:
        host_regex = None
    elif host.startswith("*."):
        host_regex = re.compile(f"^.+\\.{re.escape(host[2:])}$")
    elif host.startswith("*"):
        host_regex = re.compile(f"^(.+\\.)?{re.escape(host[1:])}$")
    else:
        host_regex = re.compile(f"^{re.escape(host)}$")

    def matches(url: httpx.URL) -> bool:
        if scheme and scheme != url.scheme:
            return False
        if host_regex is not None and not host_regex.match(url.host):
            return False
        return port is None or port == url.port

    return (0 if port is not None else 1, -len(host), -len(scheme)), matches


def _outbound_proxy(url: httpx.URL) -> str | None:
    """The outbound proxy for this address, or ``None`` for a direct
    connection, chosen as httpx chooses it: the most specific matching
    pattern wins, so a ``NO_PROXY`` entry beats a scheme's proxy."""
    patterns = sorted(
        ((*_pattern(key), proxy) for key, proxy in _proxy_mounts().items()),
        key=lambda item: item[0],
    )
    for _, matches, proxy in patterns:
        if matches(url):
            return proxy
    return None


def socks_proxies() -> list[str]:
    """The SOCKS proxies the environment or the system proxy settings name
    for connector calls, as scheme, host and port."""
    return sorted(
        {
            address_origin(proxy) or proxy.split("://", 1)[0]
            for proxy in _proxy_mounts().values()
            if proxy and proxy.lower().startswith("socks")
        }
    )


def refuse_socks_proxy(proxy: str) -> None:
    """Refuse a SOCKS proxy with the cause (M1-193): the HTTP library needs
    a package OpsMender does not install for it, and failed every call with
    an ImportError instead."""
    if not proxy.lower().startswith("socks"):
        return
    raise ValueError(
        f"The outbound proxy {address_origin(proxy) or 'set'} is a SOCKS "
        "proxy, which connector calls do not support. Use an http proxy "
        "(HTTPS_PROXY or ALL_PROXY), or exclude the connector's host with "
        "NO_PROXY."
    )


class ConnectorTransport(httpx.AsyncBaseTransport):
    """A connector's HTTP transport (M1-157).

    A direct connection goes to the address that was resolved and checked
    (see ``_AddressGuard``), with the certificate checked against the host
    name. Behind an outbound proxy (from the environment or, on macOS and
    Windows, the system proxy settings, as for OpsMender's other outbound
    calls) the host is resolved and checked here too when it can be, but
    the proxy performs the final resolution, so the pin to the checked
    address applies to direct connections only; a name that cannot be
    resolved here goes to the proxy unchecked. A host that matches
    ``NO_PROXY`` takes the direct, pinned path.
    """

    def __init__(self, ssl_context: ssl.SSLContext) -> None:
        self.ssl_context = ssl_context
        self._direct = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=_AddressGuard(httpcore.AnyIOBackend()),
        )
        self._proxied: dict[str, httpx.AsyncHTTPTransport] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        proxy = _outbound_proxy(request.url)
        if proxy is not None:
            refuse_socks_proxy(proxy)
            timeout = request.extensions.get("timeout", {}).get("connect")
            await _checked_addresses(
                request.url.host,
                request.url.port or _DEFAULT_PORTS[request.url.scheme],
                timeout,
                required=False,
            )
            transport = self._proxied.get(proxy)
            if transport is None:
                transport = httpx.AsyncHTTPTransport(
                    verify=self.ssl_context, proxy=proxy
                )
                self._proxied[proxy] = transport
            return await transport.handle_async_request(request)
        with _httpx_errors():
            response = await self._direct.handle_async_request(
                httpcore.Request(
                    method=request.method,
                    url=httpcore.URL(
                        scheme=request.url.raw_scheme,
                        host=request.url.raw_host,
                        port=request.url.port,
                        target=request.url.raw_path,
                    ),
                    headers=request.headers.raw,
                    content=request.stream,
                    extensions=request.extensions,
                )
            )
        return httpx.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_ResponseStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._direct.aclose()
        for transport in self._proxied.values():
            await transport.aclose()


def default_http_client(
    *, timeout: float = 20, verify: bool | ssl.SSLContext | None = None
) -> httpx.AsyncClient:
    """The one builder of a connector's HTTP client.

    Uses the certificate settings of the connector the call is made for,
    and checks every address it connects to (``ConnectorTransport``).
    """
    if verify is None:
        current = _CONNECTOR.get()
        verify = True if current is None else connector_verify(*current)
    context = (
        verify
        if isinstance(verify, ssl.SSLContext)
        else httpx.create_ssl_context(verify=verify)
    )
    return httpx.AsyncClient(
        transport=ConnectorTransport(context),
        timeout=timeout,
        follow_redirects=False,
    )


def connector_http_client(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """Apply the redirect and address policy even when the caller supplies
    the client."""
    client.follow_redirects = False
    client.event_hooks["request"].insert(0, _check_request)
    client.event_hooks["response"].insert(0, _reject_redirect)
    client.event_hooks["response"].insert(0, _note_answer)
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


# An HTTP field name (RFC 9110 token characters).
_FIELD_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# Headers that decide where or how a request is read, which OpsMender sets
# itself: none is a credential.
_RESERVED_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "connection"}
)


def checked_header_name(value: Any, label: str) -> str:
    """One HTTP field name, stripped, or a ValueError that does not quote a
    name that is not a valid field name (M1-193)."""
    name = str(value).strip()
    if not _FIELD_NAME.fullmatch(name):
        raise ValueError(
            f"{label}: a header name is not a valid HTTP field name "
            "(letters, digits and !#$%&'*+-.^_`|~ only, no spaces)."
        )
    if name.lower() in _RESERVED_HEADERS:
        raise ValueError(
            f"{label}: {name} cannot be set; OpsMender sets it for each request."
        )
    return name


def checked_headers(value: Any, label: str = "Request headers") -> dict[str, str]:
    """A headers credential as a JSON object of valid HTTP fields (M1-193),
    or a ValueError that never quotes a value, nor a name that is not a
    valid field name.

    Spaces and line breaks around a value are dropped: a pasted token with
    a trailing newline is the common case. One left inside a value, any
    other control character or a character outside ASCII is refused: the
    HTTP library refuses it too, and its error quotes the value.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except ValueError:
            value = None
    if not isinstance(value, dict) or not all(
        isinstance(name, str)
        and isinstance(item, (str, int, float))
        and not isinstance(item, bool)
        for name, item in value.items()
    ):
        raise ValueError(
            f"{label} must be a JSON object of header names and text values, "
            'such as {"X-Service-Token":"..."}.'
        )
    headers: dict[str, str] = {}
    for raw_name, item in value.items():
        name = checked_header_name(raw_name, label)
        text = str(item).strip()
        if any((ord(char) < 32 and char != "\t") or ord(char) > 126 for char in text):
            raise ValueError(
                f"{label}: the value of {name} holds a line break, another "
                "control character or a character outside ASCII."
            )
        headers[name] = text
    return headers


def required(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} is required")
    return text


def bounded(value: Any, name: str, limit: int, *, utf16: bool = False) -> Any:
    """``value`` when its text is at most ``limit`` characters, else a
    ValueError saying so: a call is refused before anyone is asked about
    it, not cut short or sent to the provider to fail (M1-195). With
    ``utf16`` the characters are counted as UTF-16 code units, as a
    provider written in Java or JavaScript counts them: a character outside
    the Basic Multilingual Plane, such as an emoji, counts twice."""
    if value is None:
        return value
    text = str(value)
    size = len(text.encode("utf-16-le")) // 2 if utf16 else len(text)
    if size > limit:
        unit = "UTF-16 code units" if utf16 else "characters"
        raise ValueError(f"{name} is {size:,} {unit}; at most {limit:,} are taken.")
    return value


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


def rate_limited(response: httpx.Response) -> bool:
    """A refusal that is the provider's rate limit, not a missing permission.

    GitHub, among others, answers a spent limit with 403 and the headers
    that say when to retry.
    """
    return response.status_code == 429 or (
        response.status_code == 403
        and (
            "Retry-After" in response.headers
            or response.headers.get("X-RateLimit-Remaining") == "0"
        )
    )


def status_text(provider: str, response: httpx.Response) -> str:
    """The "<provider> HTTP <status>" of an error, marked on a rate limit."""
    limited = " (rate limited)" if rate_limited(response) else ""
    return f"{provider} HTTP {response.status_code}{limited}"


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
        status_text(provider, response) + (f": {detail}" if detail else "")
    )
