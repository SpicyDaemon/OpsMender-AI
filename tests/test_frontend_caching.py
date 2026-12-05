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


# Two builds whose pages differ only in the hashed chunk names they reference:
# the hashes have a fixed length, so the pages have the same size, and an
# image builder that clamps timestamps gives them the same modification time.
BUILD_TIME = 1_700_000_000


def _export_naming(root: pathlib.Path, chunk: str) -> pathlib.Path:
    files = {
        "dashboard/approvals.html": f'<script src="/_next/static/chunks/{chunk}">',
        "dashboard/approvals.txt": f'1:I[1,["/_next/static/chunks/{chunk}"]]',
        "404.html": "<html>not found page</html>",
        f"_next/static/chunks/{chunk}": "console.log('chunk')",
        "_next/static/build-id/_buildManifest.js": "self.__BUILD_MANIFEST={}",
    }
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        os.utime(path, (BUILD_TIME, BUILD_TIME))
    return root


async def _get(root: pathlib.Path, path: str, headers: dict[str, str] | None = None):
    app = FastAPI()
    mount_frontend(app, root)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.get(path, headers=headers)


@pytest.mark.parametrize("path", ["/dashboard/approvals", "/dashboard/approvals.txt"])
async def test_a_new_build_with_equal_page_size_and_time_answers_200(
    tmp_path: pathlib.Path, path: str
):
    old = _export_naming(tmp_path / "old", "0aaaaaaaaaaaa.js")
    new = _export_naming(tmp_path / "new", "0bbbbbbbbbbbb.js")
    rel = path.lstrip("/") + ("" if path.endswith(".txt") else ".html")
    old_stat, new_stat = (old / rel).stat(), (new / rel).stat()
    assert (old_stat.st_size, old_stat.st_mtime) == (
        new_stat.st_size,
        new_stat.st_mtime,
    )

    cached = await _get(old, path)
    current = await _get(new, path)
    assert cached.headers["etag"] != current.headers["etag"]

    resp = await _get(
        new,
        path,
        headers={
            "If-None-Match": cached.headers["etag"],
            "If-Modified-Since": cached.headers.get(
                "last-modified", "Tue, 14 Nov 2023 22:13:20 GMT"
            ),
        },
    )
    assert resp.status_code == 200
    assert "0bbbbbbbbbbbb.js" in resp.text
    assert resp.headers["cache-control"] == REVALIDATE

    same = await _get(new, path, headers={"If-None-Match": current.headers["etag"]})
    assert same.status_code == 304
    assert same.headers["cache-control"] == REVALIDATE


async def test_if_modified_since_alone_never_answers_304_for_a_page(
    tmp_path: pathlib.Path,
):
    root = _export_naming(tmp_path / "new", "0bbbbbbbbbbbb.js")
    resp = await _get(
        root,
        "/dashboard/approvals",
        headers={"If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"},
    )
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == REVALIDATE


async def test_the_404_page_etag_names_the_build(tmp_path: pathlib.Path):
    old = _export_naming(tmp_path / "old", "0aaaaaaaaaaaa.js")
    new = _export_naming(tmp_path / "new", "0bbbbbbbbbbbb.js")
    old_404 = await _get(old, "/no-such-page")
    new_404 = await _get(new, "/no-such-page")
    assert old_404.status_code == new_404.status_code == 404
    assert old_404.headers["etag"] != new_404.headers["etag"]
