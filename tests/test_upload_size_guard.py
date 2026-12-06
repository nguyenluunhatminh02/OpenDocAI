"""Upload size guards: early Content-Length rejection + bounded streaming reads.

``upload_document`` and ``put_upload_bytes`` must never buffer an oversized
body in RAM: reject from the declared Content-Length when present, otherwise
read in chunks with a running counter and abort the moment the limit is
crossed — always before ``store.put``.
"""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    import opendoc_ai.api.app as api_app
    importlib.reload(api_app)

    with TestClient(api_app.app) as c:
        yield c

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _store():
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore

    return LocalObjectStore(get_settings().data_dir / "objects")


def _store_keys() -> list[str]:
    store = _store()
    root = store.root if hasattr(store, "root") else None
    if root is None or not root.exists():
        return []
    return sorted(
        str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file()
    )


def _set_max_upload_bytes(monkeypatch, value: str) -> None:
    monkeypatch.setenv("OPENDOC_MAX_UPLOAD_BYTES", value)
    from opendoc_ai.config import get_settings

    get_settings.cache_clear()


def _create_session(client, *, workspace: str = "ws_guard"):
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers={"X-Workspace": workspace},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# End-to-end: oversized one-shot POST rejected before any store write
# ---------------------------------------------------------------------------


def test_post_oversize_rejected_before_store_put(client, monkeypatch):
    _set_max_upload_bytes(monkeypatch, "16")
    data = (FIXTURES / "simple.pdf").read_bytes()
    assert len(data) > 16

    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_guard_post"},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "FILE_TOO_LARGE"

    # Rejection must happen before store.put: nothing under quarantine/ or validated/.
    keys = _store_keys()
    assert not any(k.startswith("quarantine/") for k in keys), keys
    assert not any(k.startswith("validated/") for k in keys), keys


# ---------------------------------------------------------------------------
# Early Content-Length rejection (body never read by the endpoint)
# ---------------------------------------------------------------------------


def test_put_content_length_rejected_before_body_read(client, monkeypatch):
    _set_max_upload_bytes(monkeypatch, "16")
    body = _create_session(client)

    import opendoc_ai.api.app as api_app

    def _boom(*_args, **_kwargs):
        raise AssertionError("body must not be read when Content-Length exceeds the limit")

    monkeypatch.setattr(api_app, "_read_body_capped", _boom)

    # TestClient sets Content-Length: 17 > 16 → reject before touching the body.
    put = client.put(
        body["upload_url"],
        content=b"x" * 17,
        headers={"X-Workspace": "ws_guard", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 413, put.text
    assert put.json()["code"] == "FILE_TOO_LARGE"


def test_post_content_length_rejected_before_file_read(client, monkeypatch):
    _set_max_upload_bytes(monkeypatch, "16")

    import fastapi.datastructures as fastapi_ds

    def _boom(self, *_args, **_kwargs):
        raise AssertionError("UploadFile.read must not run when Content-Length exceeds the limit")

    monkeypatch.setattr(fastapi_ds.UploadFile, "read", _boom)

    resp = client.post(
        "/api/v1/documents",
        files={"file": ("tiny.pdf", b"0123456789", "application/pdf")},
        headers={"X-Workspace": "ws_guard_post_cl"},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "FILE_TOO_LARGE"

    keys = _store_keys()
    assert not any(k.startswith("quarantine/") for k in keys), keys
    assert not any(k.startswith("validated/") for k in keys), keys


# ---------------------------------------------------------------------------
# Streaming/counter path: no usable Content-Length
# ---------------------------------------------------------------------------


class _FakeRequest:
    """Minimal Request stand-in: headers dict + async .stream() over chunks."""

    def __init__(self, chunks: list[bytes], headers: dict[str, str] | None = None):
        self.headers = headers or {}
        self._chunks = chunks
        self.consumed = 0

    async def stream(self):
        for chunk in self._chunks:
            self.consumed += 1
            yield chunk


def test_content_length_too_large_helper():
    from opendoc_ai.api.app import _content_length_too_large

    assert _content_length_too_large(_FakeRequest([]), 16) is False  # absent
    assert _content_length_too_large(_FakeRequest([], {"content-length": "abc"}), 16) is False
    assert _content_length_too_large(_FakeRequest([], {"content-length": "16"}), 16) is False
    assert _content_length_too_large(_FakeRequest([], {"content-length": "17"}), 16) is True


def test_streaming_reader_aborts_soon_after_limit():
    """No usable Content-Length: the counter path must stop at the limit,
    never consuming (nor buffering) chunks beyond it."""
    from opendoc_ai.api.app import _read_body_capped

    # Three 10-byte chunks; limit 16 → crossing happens on chunk 2, chunk 3
    # must never be consumed.
    req = _FakeRequest([b"a" * 10, b"b" * 10, b"c" * 10])
    result = asyncio.run(_read_body_capped(req, 16))
    assert result is None
    assert req.consumed == 2, "must abort as soon as the running total exceeds the limit"


def test_streaming_reader_returns_body_when_under_limit():
    from opendoc_ai.api.app import _read_body_capped

    req = _FakeRequest([b"abc", b"def", b"ghi"])
    result = asyncio.run(_read_body_capped(req, 16))
    assert result == b"abcdefghi"


def test_put_chunked_overflow_rejected_without_store_put(client, monkeypatch):
    """put_upload_bytes with a stream that overflows the limit (no usable
    Content-Length): returns the 413 envelope and never calls store.put."""
    _set_max_upload_bytes(monkeypatch, "16")
    body = _create_session(client)
    upload_id = body["upload_id"]

    import opendoc_ai.api.app as api_app
    from opendoc_ai.api.authz import Principal

    class _BoomStore:
        def put(self, *_args, **_kwargs):
            raise AssertionError("store.put must not run for an oversized body")

    monkeypatch.setattr(api_app, "_store", lambda: _BoomStore())

    class _ChunkedRequest:
        """No usable Content-Length → helper passes, stream path is used."""

        headers: dict[str, str] = {}

        async def stream(self):
            for chunk in (b"x" * 10, b"y" * 10, b"z" * 10):
                yield chunk

    resp = asyncio.run(
        api_app.put_upload_bytes(
            upload_id,
            _ChunkedRequest(),
            Principal(workspace="ws_guard", role="admin"),
        )
    )
    assert resp.status_code == 413, getattr(resp, "body", resp)
    import json as _json

    assert _json.loads(resp.body)["code"] == "FILE_TOO_LARGE"


# ---------------------------------------------------------------------------
# Happy path: valid files still upload on both routes
# ---------------------------------------------------------------------------


def test_under_limit_post_still_succeeds(client):
    data = (FIXTURES / "simple.pdf").read_bytes()
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_guard_ok"},
    )
    assert resp.status_code == 202, resp.text

    keys = _store_keys()
    assert any(k.startswith("validated/ws_guard_ok/") for k in keys), keys


def test_under_limit_two_step_upload_still_succeeds(client):
    hdrs = {"X-Workspace": "ws_guard_ok2"}
    body = _create_session(client, workspace="ws_guard_ok2")
    data = (FIXTURES / "simple.pdf").read_bytes()

    put = client.put(
        body["upload_url"],
        content=data,
        headers={**hdrs, "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text
    assert put.json()["size_bytes"] == len(data)

    done = client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=hdrs)
    assert done.status_code == 202, done.text

    keys = _store_keys()
    assert any(k.startswith("validated/ws_guard_ok2/") for k in keys), keys
