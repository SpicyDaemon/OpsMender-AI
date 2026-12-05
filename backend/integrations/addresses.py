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

# Editions that are not the provider's hosted service, so need an address
# of their own: without one the adapter falls back to the hosted service.
_ADDRESS_REQUIRED_EDITIONS = {"bitbucket": {"data_center"}}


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


def blocked_address(value: Any) -> bool:
    """Whether an IP address is link-local or a cloud metadata address."""
    address = value if not isinstance(value, str) else _ip(value)
    if address is None:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return any(address in network for network in _BLOCKED_NETWORKS)


def _origin(scheme: str, host: str, port: int | None) -> str:
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}" + (f":{port}" if port else "")


def address_origin(url: str | None) -> str | None:
    """Scheme, host and port of an address, for comparison and the audit.

    Nothing else of the address is kept: its path and query can hold a
    token.
    """
    if not url:
        return None
    try:
        parts = urlsplit(str(url).strip())
        port = parts.port
    except ValueError:
        return "<invalid address>"
    if not parts.hostname:
        return "<invalid address>"
    return _origin(parts.scheme.lower(), parts.hostname.lower(), port)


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
    if not text and edition in _ADDRESS_REQUIRED_EDITIONS.get(kind, ()):
        label = definition.label if definition else kind
        raise ValueError(
            f"base_url is required for {label} {edition.replace('_', ' ').title()}: "
            "without it the token would go to the provider's cloud service."
        )
    if text:
        check_url(text)
    return text


def check_connector_address(connector: Any) -> None:
    """The call-time check of a stored connector's address."""
    normalize_base_url(connector.kind, connector.base_url, connector.config)
