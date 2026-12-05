"""Caching headers of the static export that ``mount_frontend`` serves.

A browser that kept the HTML or a route payload of one build must not use it
after the app is replaced by another build: those answers are revalidated on
every use (``no-cache``), while the content-hashed files under
``/_next/static/`` are cached for good. A missing chunk answers a plain 404
that no one caches, never the HTML shell.

These tests use a small export tree in a temporary directory, so they run
without a frontend build.
"""

from __future__ import annotations

import os
import pathlib

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.api.static import mount_frontend

REVALIDATE = "no-cache"
IMMUTABLE = "public, max-age=31536000, immutable"

CHUNK = "/_next/static/chunks/0abc123def456.js"
BUILD_MANIFEST = "/_next/static/build-id-1/_buildManifest.js"


@pytest.fixture
def export_root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "out"
    files = {
        "index.html": "<html>home</html>",
        "404.html": "<html>not found page</html>",
        "dashboard/approvals.html": "<html>approvals</html>",
        "dashboard/approvals.txt": "0:approvals payload",
        "dashboard/approvals/__next.dashboard.approvals.__PAGE__.txt": "0:segment",
        "guide/index.html": "<html>guide</html>",
        "OpsMender-Dark.png": "png",
        CHUNK.lstrip("/"): "console.log('chunk')",
        BUILD_MANIFEST.lstrip("/"): "self.__BUILD_MANIFEST={}",
    }
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return root


@pytest.fixture
async def client(export_root: pathlib.Path):
    app = FastAPI()
    mount_frontend(app, export_root)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/dashboard/approvals",
        "/dashboard/approvals.txt",
        "/dashboard/approvals/__next.dashboard.approvals.__PAGE__.txt",
        "/guide",
        "/OpsMender-Dark.png",
    ],
)
async def test_pages_and_route_payloads_are_revalidated(client: AsyncClient, path: str):
    resp = await client.get(path)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == REVALIDATE
    assert resp.headers["etag"]


@pytest.mark.parametrize("path", [CHUNK, BUILD_MANIFEST])
async def test_hashed_build_files_are_cached_for_good(client: AsyncClient, path: str):
    resp = await client.get(path)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == IMMUTABLE


async def test_missing_chunk_is_a_plain_uncached_404(client: AsyncClient):
    resp = await client.get("/_next/static/chunks/07sorpkmktryc.js")
    assert resp.status_code == 404
    assert "text/html" not in resp.headers["content-type"]
    assert "not found page" not in resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert "etag" not in resp.headers


async def test_missing_chunk_head_is_a_plain_uncached_404(client: AsyncClient):
    resp = await client.head("/_next/static/chunks/07sorpkmktryc.js")
    assert resp.status_code == 404
    assert "text/html" not in resp.headers["content-type"]
    assert resp.headers["cache-control"] == "no-store"


async def test_unknown_page_gets_the_404_page_revalidated(client: AsyncClient):
    resp = await client.get("/dashboard/no-such-page")
    assert resp.status_code == 404
    assert "text/html" in resp.headers["content-type"]
    assert "not found page" in resp.text
    assert resp.headers["cache-control"] == REVALIDATE


@pytest.mark.parametrize(
    ("path", "policy"),
    [("/dashboard/approvals", REVALIDATE), (CHUNK, IMMUTABLE)],
)
async def test_head_carries_the_same_policy(
    client: AsyncClient, path: str, policy: str
):
    resp = await client.head(path)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == policy


@pytest.mark.parametrize(
    ("path", "policy"),
    [
        ("/dashboard/approvals", REVALIDATE),
        ("/dashboard/approvals.txt", REVALIDATE),
        (CHUNK, IMMUTABLE),
    ],
)
async def test_unchanged_file_answers_304_with_the_same_policy(
    client: AsyncClient, path: str, policy: str
):
    first = await client.get(path)
    etag = first.headers["etag"]

    resp = await client.get(path, headers={"If-None-Match": etag})
    assert resp.status_code == 304
    assert resp.content == b""
    assert resp.headers["etag"] == etag
    assert resp.headers["cache-control"] == policy


async def test_replaced_file_answers_200_to_the_old_etag(
    client: AsyncClient, export_root: pathlib.Path
):
    first = await client.get("/dashboard/approvals")
    page = export_root / "dashboard" / "approvals.html"
    page.write_text("<html>approvals from the new build</html>")
    stat = page.stat()
    # A new build writes the file later; make sure the mtime moves even on a
    # file system with coarse timestamps.
    os.utime(page, (stat.st_atime, stat.st_mtime + 10))

    resp = await client.get(
        "/dashboard/approvals", headers={"If-None-Match": first.headers["etag"]}
    )
    assert resp.status_code == 200
    assert "new build" in resp.text
    assert resp.headers["cache-control"] == REVALIDATE
