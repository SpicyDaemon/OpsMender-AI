"""How a connection test reads the provider's answer (M1-151).

A connection test passes only on the provider's own answer to an
authenticated read: a JSON body that carries what the provider always sends
there. The credential is proven first, on a route that tells a known caller
from an anonymous one, unless the provider is known to refuse a wrong
credential with 401 everywhere: some providers serve a public repository or
project to a wrong credential as to an anonymous caller. Then, when the
connector has a default (a repository, a project, a job, a team), the test
reads it, so a credential that cannot reach it fails with the default named.
A refusal, a rate limit, a page from a proxy or a sign-in screen, or an
answer that is not the default is a failure that says which of the
credential, the permission, the address, the certificate or the default is
wrong.
"""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable, Literal

import httpx

from backend.integrations.base import IntegrationResult
from backend.integrations.http import response_error, untrusted_certificate

Expect = str | Callable[[Any], bool]

# Every adapter's refusal reads "<provider> HTTP <status>: <detail>", with
# " (rate limited)" after the status when it is one (``http.status_text``).
_STATUS = re.compile(r"\bHTTP ([0-9]{3})\b")
_RATE_LIMITED = "(rate limited)"


def _not_the_api(provider: str, status: int | None = None) -> IntegrationResult:
    answered = f"HTTP {status} with a page" if status else "with a page"
    return IntegrationResult.failure(
        f"The base URL answered {answered}, not with {provider}'s API: a proxy "
        "or a sign-in page may stand in front of it. Enter the address "
        f"OpsMender should call {provider} at."
    )


def rejected(provider: str, reason: str) -> IntegrationResult:
    """The message for a credential the provider did not accept."""
    return IntegrationResult.failure(
        f"{provider} rejected the credential ({reason}). Check it, and the "
        "username or email where one is needed, and save it again."
    )


def sign_in_page(provider: str) -> IntegrationResult:
    """The rejected credential of a sign-in page answered with HTTP 203.

    Azure DevOps answers a token it does not accept with its sign-in page
    and 203, which reads as success by status alone. The message carries
    "<provider> HTTP 203" as a refusal carries its status (M1-191).
    """
    return rejected(provider, f"{provider} HTTP 203: it answered with its sign-in page")


#: How a provider says a credential it knows was granted too narrow a scope:
#: Atlassian's "Unauthorized; scope does not match" (401) for a scoped API
#: token or an OAuth grant. Matched as these words only, so that a wrong
#: credential is never taken for a limited one.
_SCOPE_MISMATCH = ("scope does not match",)

#: Which refusals of an identity read still prove a credential the provider
#: knows (see ``probe``).
Limited = Literal["scope", "refusal", "any"]


def _scope_mismatch(text: str) -> bool:
    return any(words in text.lower() for words in _SCOPE_MISMATCH)


def _limited(failure: IntegrationResult, limited: Limited | None) -> bool:
    status = _status(failure)
    text = failure.error or ""
    if limited is None or status not in (401, 403) or _RATE_LIMITED in text:
        return False
    if _scope_mismatch(text) or limited == "any":
        return True
    return limited == "refusal" and status == 403


def _status(failure: IntegrationResult) -> int | None:
    match = _STATUS.search(failure.error or "")
    return int(match.group(1)) if match else None


def refusal(
    provider: str, failure: IntegrationResult, scope: str | None = None
) -> IntegrationResult:
    """One message for each kind of refusal, naming the default if any."""
    status = _status(failure)
    if status == 203:
        # Already worded as a rejected credential (``sign_in_page``).
        return failure
    reason = (failure.error or "").rstrip(". ") or f"{provider} refused"
    if status == 429 or _RATE_LIMITED in reason:
        # Neither the credential nor the default was judged.
        return IntegrationResult.failure(
            f"{provider} is rate limiting this credential ({reason}). Wait, and "
            "test again: the credential and the default were not checked."
        )
    if status in (401, 403) and _scope_mismatch(reason):
        # The provider knows the credential; it was granted less than this
        # read needs, which is no reason to call it wrong.
        return IntegrationResult.failure(
            f"{provider} knows the credential, but it was not granted a scope "
            f"this read needs ({reason}). Grant the scope, or set the "
            "connector's default so Test reads that instead."
        )
    if status == 401:
        return rejected(provider, reason)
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


def _graphql_unauthenticated(body: Any) -> str | None:
    """The message of a GraphQL error that marks an authentication error.

    A GraphQL server may carry it with any HTTP status, 200 and 400
    included, so it is read from the body.
    """
    if not isinstance(body, dict) or not isinstance(body.get("errors"), list):
        return None
    for error in body["errors"]:
        extensions = error.get("extensions") if isinstance(error, dict) else None
        if not isinstance(extensions, dict):
            continue
        marks = f"{extensions.get('type') or ''} {extensions.get('code') or ''}"
        if "authentication" in marks.lower() or "unauthenticated" in marks.lower():
            return " ".join(str(error.get("message") or "not authenticated").split())
    return None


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
    limited: Limited | None = None,
) -> tuple[Any, IntegrationResult | None]:
    """Await one connection-test read and judge the answer.

    ``request`` is the adapter's own request: an ``httpx.Response``, the
    ``(response, failure)`` pair most adapters return, or a body the
    adapter already parsed. ``expect`` is the key the provider's answer
    always carries, or a check of the body. ``scope`` names the configured
    default being read, such as "repository 'acme/service'".

    ``limited`` is for an identity read a valid but narrowly scoped
    credential may be refused, followed by a read of the default that must
    then succeed. Such a refusal returns neither a body nor a failure:
    "scope" takes only a refusal that says the scope does not match,
    "refusal" also any 403 (for a provider that answers a wrong credential
    with 401, not 403), "any" also a 401 (Azure DevOps, whose caller must
    then prove itself another way, see ``azure_devops.prove_private_project``).
    A rate limit is never one.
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
    return judge(provider, result, expect=expect, scope=scope, limited=limited)


def judge(
    provider: str,
    result: Any,
    *,
    expect: Expect,
    scope: str | None = None,
    limited: Limited | None = None,
) -> tuple[Any, IntegrationResult | None]:
    """Judge an answer already in hand (see ``probe``)."""
    response, failure = result if isinstance(result, tuple) else (result, None)
    if isinstance(response, httpx.Response):
        try:
            body = response.json()
        except ValueError:
            body = None
        unauthenticated = _graphql_unauthenticated(body)
        if unauthenticated:
            return None, rejected(
                provider, f"{provider} HTTP {response.status_code}: {unauthenticated}"
            )
        if response.status_code >= 400:
            failure = response_error(provider, response)
    if failure is not None:
        if _limited(failure, limited):
            return None, None
        return None, refusal(provider, failure, scope)
    if not isinstance(response, httpx.Response):
        return _expected(provider, response, expect, scope)
    status = response.status_code
    if status == 203:
        return None, sign_in_page(provider)
    if not isinstance(body, (dict, list)):
        return None, _not_the_api(provider, status)
    return _expected(provider, body, expect, scope)
