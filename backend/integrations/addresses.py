"""Where a connector may send its credentials (M1-157).

A connector's address is checked when it is saved and again when it is
used: https unless the deployment allows plain http, no user name or
password in the address, never a link-local or cloud metadata address,
and only for a kind that takes an address at all. Private networks and
loopback stay allowed: a self-hosted connector normally lives there.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Any
from urllib.parse import urlsplit

# The deployment, not a workspace admin, decides whether a connector may
# send its credentials unencrypted.
ALLOW_HTTP_ENV = "OPSMENDER_CONNECTOR_ALLOW_HTTP"

_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "169.254.0.0/16",  # IPv4 link-local, the cloud metadata service
        "fe80::/10",  # IPv6 link-local
        "fd00:ec2::254/128",  # AWS metadata service over IPv6
        "100.100.100.200/32",  # Alibaba Cloud metadata service
    )
)
_BLOCKED_NAMES = frozenset({"metadata.google.internal", "metadata.goog"})

# The hosted edition of a kind whose other editions need an address of
# their own: without one the adapter falls back to the hosted service.
_HOSTED_EDITIONS = {"bitbucket": "cloud"}

# Credentials that name where other credentials are sent, with the address
# used when they are blank: changing one is a move like changing the base
# URL (Google's service-account token URI).
ADDRESS_CREDENTIALS = {"token_uri": "https://oauth2.googleapis.com/token"}


def plain_http_allowed() -> bool:
    return os.environ.get(ALLOW_HTTP_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a host stands for when it is written as one.

    Resolvers also read the legacy IPv4 forms (``2852039166``,
    ``0xa9fea9fe``, ``169.254.43518``), so those count as addresses too.
    """
    text = host.strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(text))
    except (OSError, ValueError):
        return None


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


def _embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address carries: mapped (``::ffff:a.b.c.d``),
    6to4 (``2002::/16``), NAT64 (``64:ff9b::/96``) or IPv4-compatible
    (``::a.b.c.d``)."""
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address in _NAT64 or (address in _IPV4_COMPATIBLE and int(address) > 1):
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def blocked_address(value: Any) -> bool:
    """Whether an IP address is link-local or a cloud metadata address,
    also when it is written inside an IPv6 address."""
    address = value if not isinstance(value, str) else _ip(value)
    if address is None:
        return False
    candidates = [address]
    if isinstance(address, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(address)
        if embedded is not None:
            candidates.append(embedded)
    return any(
        candidate in network
        for candidate in candidates
        for network in _BLOCKED_NETWORKS
        if candidate.version == network.version
    )


_DEFAULT_PORTS = {"http": 80, "https": 443}

# Where a kind's adapter sends its calls when the address is left blank, so
# that blank and the same address written out count as one origin.
_DEFAULT_ADDRESSES = {
    "github": "https://api.github.com",
    "gitlab": "https://gitlab.com",
    "bitbucket": "https://api.bitbucket.org",
    "azure_devops": "https://dev.azure.com",
    "azure_pipelines": "https://dev.azure.com",
    "circleci": "https://circleci.com",
    "terraform_cloud": "https://app.terraform.io",
    "statuspage": "https://api.statuspage.io",
}


def _origin(scheme: str, host: str, port: int | None) -> str:
    host = host.rstrip(".")
    shown = f"[{host}]" if ":" in host else host
    if port is None or _DEFAULT_PORTS.get(scheme) == port:
        return f"{scheme}://{shown}"
    return f"{scheme}://{shown}:{port}"


def address_origin(url: str | None) -> str | None:
    """Scheme, host and port of an address, for comparison and the audit.

    Nothing else of the address is kept: its path and query can hold a
    token. A default port and a trailing dot on the host are left out, as
    they name the same server.
    """
    if not url or not str(url).strip():
        return None
    try:
        parts = urlsplit(str(url).strip())
        port = parts.port
    except ValueError:
        return "<invalid address>"
    if not parts.hostname:
        return "<invalid address>"
    return _origin(parts.scheme.lower(), parts.hostname.lower(), port)


def effective_origin(kind: str, url: str | None) -> str | None:
    """The origin a connector of this kind sends its credentials to.

    A kind that always uses its provider's own address has one fixed
    origin whatever is stored; a blank address is the kind's default one.
    """
    from backend.integrations.registry import get_kind

    definition = get_kind(kind)
    if definition is not None and not definition.supports_base_url:
        return f"the {definition.label} service"
    return address_origin(url) or address_origin(_DEFAULT_ADDRESSES.get(kind))


def check_url(url: str, name: str = "base_url") -> None:
    """Refuse an address a connector must not send its credentials to."""
    text = str(url).strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid address.") from exc
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if scheme not in {"http", "https"} or not host:
        raise ValueError(
            f"{name} must be a full https address, such as https://service.example.com."
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError(
            f"{name} cannot hold a user name or password. Enter them in the "
            "connector's credentials instead."
        )
    origin = _origin(scheme, host, port)
    if host in _BLOCKED_NAMES or blocked_address(host):
        raise ValueError(
            f"{name} {origin} is a link-local or cloud metadata address. "
            "OpsMender does not connect connectors there."
        )
    if scheme == "http" and not plain_http_allowed():
        raise ValueError(
            f"{name} {origin} uses plain http, which would send the "
            "connector's credentials unencrypted. Use https, or set "
            f"{ALLOW_HTTP_ENV}=true on the OpsMender server to allow plain "
            "http for connectors."
        )


def normalize_base_url(
    kind: str, base_url: str | None, config: dict[str, Any] | None = None
) -> str | None:
    """The address to store for a connector, or a ValueError saying why not.

    Also run before every call, so a row saved before these rules, or
    written outside the API, is held to them as well.
    """
    from backend.integrations.registry import get_kind

    text = str(base_url or "").strip() or None
    definition = get_kind(kind)
    if text and definition is not None and not definition.supports_base_url:
        raise ValueError(
            f"{definition.label} connectors use the provider's own address; "
            "leave base_url empty."
        )
    edition = str((config or {}).get("edition") or "")
    hosted = _HOSTED_EDITIONS.get(kind)
    if not text and hosted and edition and edition != hosted:
        label = definition.label if definition else kind
        raise ValueError(
            f"base_url is required for {label} {edition.replace('_', ' ').title()}: "
            "without it the token would go to the provider's cloud service."
        )
    if text:
        if "#" in text:
            raise ValueError("base_url cannot hold a fragment (#).")
        check_url(text)
    return text


def check_connector_address(connector: Any) -> None:
    """The call-time check of a stored connector's address."""
    normalize_base_url(connector.kind, connector.base_url, connector.config)
