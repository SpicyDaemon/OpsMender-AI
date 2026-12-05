"""How a connection test reads the provider's answer (M1-151).

A connection test passes only on the provider's own answer to an
authenticated read: a JSON body that carries what the provider always sends
there. When the connector has a default (a repository, a project, a job, a
team), the read is of that default, so a credential limited to it passes and
one that cannot reach it fails with the default named. A refusal, a page
from a proxy or a sign-in screen, or an answer that is not the default is a
failure that says which of the credential, the permission, the address, the
certificate or the default is wrong.
"""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

import httpx

from backend.integrations.base import IntegrationResult
from backend.integrations.http import response_error, untrusted_certificate

Expect = str | Callable[[Any], bool]

# Every adapter's refusal reads "<provider> HTTP <status>: <detail>".
_STATUS = re.compile(r"\bHTTP ([0-9]{3})\b")


def _not_the_api(provider: str, status: int | None = None) -> IntegrationResult:
    answered = f"HTTP {status} with a page" if status else "with a page"
    return IntegrationResult.failure(
        f"The base URL answered {answered}, not with {provider}'s API: a proxy "
        "or a sign-in page may stand in front of it. Enter the address "
        f"OpsMender should call {provider} at."
    )


def refusal(
    provider: str, failure: IntegrationResult, scope: str | None = None
) -> IntegrationResult:
    """One message for each kind of refusal, naming the default if any."""
    match = _STATUS.search(failure.error or "")
    status = int(match.group(1)) if match else None
    reason = (failure.error or "").rstrip(". ") or f"{provider} refused"
    if status == 401:
        return IntegrationResult.failure(
            f"{provider} rejected the credential ({reason}). Check it, and the "
            "username or email where one is needed, and save it again."
        )
    if scope:
        if status == 403:
            return IntegrationResult.failure(
                f"{provider} refused to show the {scope} to this credential "
                f"({reason}). Give the credential access to it, or change the "
                "default."
            )
        if status == 404:
            return IntegrationResult.failure(
                f"{provider} does not show the {scope} to this credential "
                f"({reason}). Check the name, and that the credential covers it."
            )
        return IntegrationResult.failure(
            f"{provider} could not read the {scope} ({reason})."
        )
    if status == 403:
        return IntegrationResult.failure(
            f"{provider} refused this read ({reason}): the credential lacks a "
            "permission or scope it needs."
        )
    if status == 404:
        return IntegrationResult.failure(
            f"{provider} answered {reason} where its API should be. Check the base URL."
        )
    return failure


def _expected(
    provider: str, body: Any, expect: Expect, scope: str | None
) -> tuple[Any, IntegrationResult | None]:
    if callable(expect):
        found = expect(body)
    else:
        found = isinstance(body, dict) and body.get(expect) is not None
    if found:
        return body, None
    what = f"the {scope}" if scope else f"{provider}'s API"
    return None, IntegrationResult.failure(
        f"The base URL answered, but not with {what}. Check the base URL."
    )


async def probe(
    provider: str,
    request: Awaitable[Any],
    *,
    expect: Expect,
    scope: str | None = None,
) -> tuple[Any, IntegrationResult | None]:
    """Await one connection-test read and judge the answer.

    ``request`` is the adapter's own request: an ``httpx.Response``, the
    ``(response, failure)`` pair most adapters return, or a body the
    adapter already parsed. ``expect`` is the key the provider's answer
    always carries, or a check of the body. ``scope`` names the configured
    default being read, such as "repository 'acme/service'".
    """
    try:
        result = await request
    except httpx.ConnectError as exc:
        untrusted = untrusted_certificate(provider, exc)
        if untrusted is not None:
            return None, untrusted
        reason = " ".join(str(exc).split())[:160] or type(exc).__name__
        return None, IntegrationResult.failure(
            f"OpsMender could not connect to {provider} at the base URL "
            f"({reason}). Check the address and that OpsMender can reach it."
        )
    except httpx.TimeoutException:
        return None, IntegrationResult.failure(
            f"{provider} did not answer in time. Check the base URL and that "
            "OpsMender can reach it."
        )
    except json.JSONDecodeError:
        # An adapter that parses before returning met a page, not JSON.
        return None, _not_the_api(provider)
    return judge(provider, result, expect=expect, scope=scope)


def judge(
    provider: str, result: Any, *, expect: Expect, scope: str | None = None
) -> tuple[Any, IntegrationResult | None]:
    """Judge an answer already in hand (see ``probe``)."""
    response, failure = result if isinstance(result, tuple) else (result, None)
    if failure is not None:
        return None, refusal(provider, failure, scope)
    if not isinstance(response, httpx.Response):
        return _expected(provider, response, expect, scope)
    status = response.status_code
    if status >= 400:
        return None, refusal(provider, response_error(provider, response), scope)
    if status == 203:
        # Azure DevOps answers a token it does not accept with its sign-in
        # page and 203, which reads as success by status alone.
        return None, IntegrationResult.failure(
            f"{provider} answered with a sign-in page (HTTP 203): it did not "
            "accept the credential. Check it and save it again."
        )
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, (dict, list)):
        return None, _not_the_api(provider, status)
    return _expected(provider, body, expect, scope)
