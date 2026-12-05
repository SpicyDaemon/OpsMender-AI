"""Serve the Next.js static export from FastAPI.

The frontend is built with ``output: 'export'`` which produces one HTML file
per route under ``frontend/out/``. This module registers a catch-all GET
handler that resolves incoming paths to those files:

* ``/`` → ``index.html``
* ``/login`` → ``login.html``
* ``/dashboard/incidents`` → ``dashboard/incidents.html``
* ``/dashboard/incidents/detail`` → ``dashboard/incidents/detail.html``
* ``/_next/static/...`` → the matching chunk file
* a missing file under ``/_next/static/`` → a plain 404
* anything else unresolved → ``404.html`` with a 404 status

Caching: the pages and the route payloads (``.txt``) of one build name that
build's chunks, so a browser must revalidate them on every use
(``no-cache``); otherwise it may reuse them after an upgrade and ask for
chunks that no longer exist. Their ETag carries a tag of the build, so a
page of another build never matches it, and only a matching ETag answers
304. The files under ``/_next/static/`` are named by their content (or sit
in a folder named by the build), so they are cached for good. A missing one
answers a 404 that no one caches, never the HTML 404 page.

The handler is registered AFTER the API routers, so specific API routes
(``/auth/login``, ``/incidents``, ``/ws/sessions/{id}/stream``, etc.) win on
match. Any GET request that isn't claimed by an API route falls through here.
"""

from __future__ import annotations

import hashlib
import logging
import pathlib

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from starlette.staticfiles import NotModifiedResponse

_LOG = logging.getLogger(__name__)

_REVALIDATE = "no-cache"
_IMMUTABLE = "public, max-age=31536000, immutable"
_BUILD_FILES = ("_next", "static")


def _build_tag(root: pathlib.Path) -> str:
    """A short tag that changes whenever the build changes.

    Every file under ``_next/static/`` is named by a hash of its content or
    sits in the folder named by the build ID, so the sorted list of names
    changes with any build; hashing the names spares reading the files.
    File size and time cannot stand in for it: two builds of a page that
    differ only in the fixed-length chunk hashes it names have the same
    size, and image builders may give every file the same time.
    """
    build_dir = root.joinpath(*_BUILD_FILES)
    names = sorted(
        path.relative_to(build_dir).as_posix()
        for path in build_dir.rglob("*")
        if path.is_file()
    )
    return hashlib.sha256("\n".join(names).encode()).hexdigest()[:12]


def _etag_matches(etag: str, if_none_match: str | None) -> bool:
    if not if_none_match:
        return False
    tags = [tag.strip().removeprefix("W/") for tag in if_none_match.split(",")]
    return etag in tags


def mount_frontend(app: FastAPI, static_dir: pathlib.Path | str) -> None:
    """Register the catch-all handler if ``static_dir`` exists.

    Silently skips registration in dev mode where the frontend is served
    separately (e.g. ``next dev`` on :3000).
    """
    root = pathlib.Path(static_dir).resolve()
    if not root.is_dir():
        _LOG.info(
            "frontend static dir not found at %s; skipping SPA mount (dev mode?)",
            root,
        )
        return

    index_file = root / "index.html"
    not_found_file = root / "404.html"
    build_tag = _build_tag(root)

    def revalidated_headers(path: pathlib.Path) -> dict[str, str]:
        stat = path.stat()
        etag = f'"{build_tag}-{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        return {"Cache-Control": _REVALIDATE, "ETag": etag}

    # GET + HEAD: HEAD requests come from health checkers, link previewers,
    # and prefetchers. FastAPI doesn't auto-derive HEAD from GET, so register
    # both explicitly.
    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    async def _serve_frontend(full_path: str, request: Request):
        safe_path = full_path.lstrip("/")
        # Reject traversal attempts up-front.
        if ".." in safe_path.split("/"):
            raise HTTPException(status_code=400, detail="invalid path")
        candidates: list[pathlib.Path] = []
        if not safe_path:
            candidates.append(index_file)
        else:
            candidates.append(root / safe_path)
            candidates.append(root / f"{safe_path}.html")
            candidates.append(root / safe_path / "index.html")
            # Next.js 16 RSC prefetch payload rewrite. Requests like
            #   /dashboard/incidents/__next.dashboard.incidents.__PAGE__.txt
            # actually map to the nested file
            #   /dashboard/incidents/__next.dashboard/incidents/__PAGE__.txt
            # i.e. the first dot after `__next` is part of the directory name
            # `__next.<first>`; all subsequent dots in the basename are
            # directory separators. Add the rewritten path as a fallback
            # candidate so these prefetch requests stop 404'ing.
            candidate_path = pathlib.Path(safe_path)
            base = candidate_path.name
            if base.startswith("__next.") and base.endswith(".txt"):
                stem = base[: -len(".txt")]
                parts = stem.split(".")
                if len(parts) >= 3:
                    rewritten_basename = (
                        f"{parts[0]}.{parts[1]}/" + "/".join(parts[2:]) + ".txt"
                    )
                    candidates.append(root / candidate_path.parent / rewritten_basename)

        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except (OSError, RuntimeError):
                continue
            # Ensure we never escape the static root via symlinks.
            if root not in resolved.parents and resolved != root:
                continue
            if resolved.is_file():
                is_build_file = resolved.relative_to(root).parts[:2] == _BUILD_FILES
                # Next.js App Router navigation payloads are emitted as `.txt`
                # files. The client router only accepts them as RSC flight data
                # when served as `text/x-component`; the default `text/plain`
                # (guessed from the extension) makes it reject the payload and
                # fall back to a full-page reload - the whole-shell black flash
                # on every in-app navigation. Force the correct content type so
                # client-side navigation works and the layout persists.
                response = FileResponse(
                    resolved,
                    media_type="text/x-component"
                    if resolved.suffix == ".txt"
                    else None,
                    headers={"Cache-Control": _IMMUTABLE}
                    if is_build_file
                    else revalidated_headers(resolved),
                    stat_result=resolved.stat(),
                )
                # Only the ETag decides a 304. If-Modified-Since is ignored:
                # another build may carry the same file times. Last-Modified
                # stays on the answer because Starlette reads it for If-Range.
                if _etag_matches(
                    response.headers["etag"], request.headers.get("if-none-match")
                ):
                    return NotModifiedResponse(response.headers)
                return response

        if pathlib.PurePosixPath(safe_path).parts[:2] == _BUILD_FILES:
            return PlainTextResponse(
                "not found", status_code=404, headers={"Cache-Control": "no-store"}
            )
        if not_found_file.is_file():
            return FileResponse(
                not_found_file,
                status_code=404,
                headers=revalidated_headers(not_found_file),
            )
        raise HTTPException(status_code=404, detail="not found")

    _LOG.info("frontend mounted from %s", root)
