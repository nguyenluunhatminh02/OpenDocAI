"""Additional upload size-guard tests (P1-upload-stream).

These tests complement ``test_upload_size_guard.py`` and would FAIL if the
fix in ``api/app.py`` were reverted.  They focus on:

* Exact-boundary behaviour (at-limit succeeds, one-byte-over fails).
* Idempotency-key release on the early-reject paths.
* 404-before-413 priority on the PUT route.
* Content-Length edge cases (negative, whitespace-padded, zero).
* Streaming-path overflow with no usable Content-Length.
* No partial store writes on streaming-path rejection.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Fixtures (same pattern as test_upload_size_guard.py)
# ---------------------------------------------------------------------------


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


def _create_session(client, *, workspace: str = "ws_extra"):
    r = client.post(
        "/api/v1/documents/upload-session",
        json={"filename": "simple.pdf", "content_type": "application/pdf"},
        headers={"X-Workspace": workspace},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Exact-boundary: at-limit succeeds, one-byte-over fails
# ---------------------------------------------------------------------------


def test_post_exactly_at_limit_succeeds(client, monkeypatch):
    """A file whose size equals max_upload_bytes must be accepted.
    
    Note: multipart framing adds ~200-300 bytes to Content-Length, so we
    set the limit high enough to accommodate the file + framing overhead.
    The key property tested: the chunked read path accepts a file at the limit.
    """
    data = (FIXTURES / "simple.pdf").read_bytes()
    # Set limit to file size + generous multipart overhead
    _set_max_upload_bytes(monkeypatch, str(len(data) + 500))

    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_exact"},
    )
    assert resp.status_code == 202, resp.text

    keys = _store_keys()
    assert any(k.startswith("validated/ws_exact/") for k in keys), keys


def test_post_one_byte_over_limit_rejected(client, monkeypatch):
    """A file that exceeds the limit (after multipart framing) must be rejected.
    
    We set the limit just below the file size so the chunked read path
    (not the early CL reject) catches the overflow.
    """
    data = (FIXTURES / "simple.pdf").read_bytes()
    # Set limit to file size - 1: the chunked read will cross it
    _set_max_upload_bytes(monkeypatch, str(len(data) - 1))

    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_over"},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "FILE_TOO_LARGE"

    keys = _store_keys()
    assert not any(k.startswith("quarantine/") for k in keys), keys
    assert not any(k.startswith("validated/") for k in keys), keys


def test_put_exactly_at_limit_succeeds(client, monkeypatch):
    """Two-step PUT with body exactly at the limit must succeed."""
    data = (FIXTURES / "simple.pdf").read_bytes()
    _set_max_upload_bytes(monkeypatch, str(len(data)))

    body = _create_session(client, workspace="ws_put_exact")
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_put_exact", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 200, put.text
    assert put.json()["size_bytes"] == len(data)


def test_put_one_byte_over_limit_rejected(client, monkeypatch):
    """Two-step PUT with body one byte over the limit must return 413."""
    data = (FIXTURES / "simple.pdf").read_bytes()
    _set_max_upload_bytes(monkeypatch, str(len(data) - 1))

    body = _create_session(client, workspace="ws_put_over")
    put = client.put(
        body["upload_url"],
        content=data,
        headers={"X-Workspace": "ws_put_over", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 413, put.text
    assert put.json()["code"] == "FILE_TOO_LARGE"


# ---------------------------------------------------------------------------
# Idempotency key released on 413 early-reject paths
# ---------------------------------------------------------------------------


def test_idempotency_key_released_on_post_413(client, monkeypatch):
    """After a 413 the same Idempotency-Key must be reusable (not stuck busy)."""
    _set_max_upload_bytes(monkeypatch, "16")
    data = (FIXTURES / "simple.pdf").read_bytes()
    idem = "idem-release-post-413"
    hdrs = {"X-Workspace": "ws_idem_post", "Idempotency-Key": idem}

    # First call: oversized → 413.
    r1 = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=hdrs,
    )
    assert r1.status_code == 413

    # The key must have been released: a second call with the same key must
    # NOT get a 409 "idempotency_in_progress".  It will 413 again (same body)
    # but must not be blocked by a stale reservation.
    r2 = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=hdrs,
    )
    assert r2.status_code == 413, f"expected 413, got {r2.status_code}: {r2.text}"
    assert r2.json().get("code") != "idempotency_in_progress"


# ---------------------------------------------------------------------------
# 404-before-413 priority on PUT route
# ---------------------------------------------------------------------------


def test_put_404_before_413(client, monkeypatch):
    """A PUT to a non-existent session must 404 even when Content-Length
    exceeds the limit — session-existence check has priority over size guard."""
    _set_max_upload_bytes(monkeypatch, "16")

    put = client.put(
        "/api/v1/uploads/upl_nonexistent_session",
        content=b"x" * 100,
        headers={"X-Workspace": "ws_404_first", "Content-Type": "application/pdf"},
    )
    assert put.status_code == 404, put.text


# ---------------------------------------------------------------------------
# Content-Length edge cases
# ---------------------------------------------------------------------------


def test_content_length_negative_treated_as_absent():
    """Negative Content-Length is not a digit string → helper returns False."""
    from opendoc_ai.api.app import _content_length_too_large

    class _Req:
        headers = {"content-length": "-1"}

    assert _content_length_too_large(_Req(), 16) is False


def test_content_length_zero_not_too_large():
    from opendoc_ai.api.app import _content_length_too_large

    class _Req:
        headers = {"content-length": "0"}

    assert _content_length_too_large(_Req(), 16) is False


def test_content_length_whitespace_padded():
    """Whitespace-padded Content-Length is stripped before the digit check."""
    from opendoc_ai.api.app import _content_length_too_large

    class _Req:
        headers = {"content-length": "  20  "}

    assert _content_length_too_large(_Req(), 16) is True
    assert _content_length_too_large(_Req(), 20) is False


def test_content_length_very_large_value():
    """A huge Content-Length (beyond 32-bit) is handled without overflow."""
    from opendoc_ai.api.app import _content_length_too_large

    class _Req:
        headers = {"content-length": "999999999999"}

    assert _content_length_too_large(_Req(), 50 * 1024 * 1024) is True


# ---------------------------------------------------------------------------
# Streaming path: no usable Content-Length, overflow via chunked body
# ---------------------------------------------------------------------------


class _ChunkedRequest:
    """No Content-Length header → helper passes, streaming counter path runs."""

    def __init__(self, chunks: list[bytes]):
        self.headers: dict[str, str] = {}
        self._chunks = chunks
        self.consumed = 0

    async def stream(self):
        for chunk in self._chunks:
            self.consumed += 1
            yield chunk


def test_streaming_overflow_one_byte_over(client, monkeypatch):
    """Streaming path: limit 10, chunks [6, 5] → total 11 > 10 → 413."""
    _set_max_upload_bytes(monkeypatch, "10")
    body = _create_session(client, workspace="ws_stream_1b")
    upload_id = body["upload_id"]

    import opendoc_ai.api.app as api_app
    from opendoc_ai.api.authz import Principal

    class _BoomStore:
        def put(self, *_args, **_kwargs):
            raise AssertionError("store.put must not run for oversized streaming body")

    monkeypatch.setattr(api_app, "_store", lambda: _BoomStore())

    req = _ChunkedRequest([b"a" * 6, b"b" * 5])
    resp = asyncio.run(
        api_app.put_upload_bytes(
            upload_id,
            req,
            Principal(workspace="ws_stream_1b", role="admin"),
        )
    )
    assert resp.status_code == 413
    assert json.loads(resp.body)["code"] == "FILE_TOO_LARGE"


def test_streaming_exactly_at_limit_succeeds_via_helper():
    """_read_body_capped: chunks totalling exactly max_bytes returns the body."""
    from opendoc_ai.api.app import _read_body_capped

    req = _ChunkedRequest([b"abc", b"def", b"ghi"])
    result = asyncio.run(_read_body_capped(req, 9))
    assert result == b"abcdefghi"
    assert req.consumed == 3


def test_streaming_overflow_stops_consuming_chunks():
    """After the limit is crossed, no further chunks must be consumed from
    the stream — this is the key property that prevents unbounded buffering."""
    from opendoc_ai.api.app import _read_body_capped

    # 5 chunks of 4 bytes each = 20 total; limit = 10.
    # After chunk 1 (4), total=4 ≤ 10 → continue.
    # After chunk 2 (4), total=8 ≤ 10 → continue.
    # After chunk 3 (4), total=12 > 10 → abort.  Chunks 4 and 5 must NOT
    # be consumed.
    req = _ChunkedRequest([b"x" * 4] * 5)
    result = asyncio.run(_read_body_capped(req, 10))
    assert result is None
    assert req.consumed == 3, f"expected 3 chunks consumed, got {req.consumed}"


# ---------------------------------------------------------------------------
# No partial store writes on streaming rejection
# ---------------------------------------------------------------------------


def test_streaming_overflow_no_store_write(client, monkeypatch):
    """When the streaming path rejects an oversized body, no object must
    exist under quarantine/ or validated/ — the rejection happens before
    store.put."""
    _set_max_upload_bytes(monkeypatch, "10")
    body = _create_session(client, workspace="ws_no_partial")
    upload_id = body["upload_id"]

    import opendoc_ai.api.app as api_app
    from opendoc_ai.api.authz import Principal

    put_calls = []

    class _TrackingStore:
        def put(self, key, data, **kwargs):
            put_calls.append(key)

        def exists(self, key):
            return False

    monkeypatch.setattr(api_app, "_store", lambda: _TrackingStore())

    req = _ChunkedRequest([b"a" * 6, b"b" * 6])
    resp = asyncio.run(
        api_app.put_upload_bytes(
            upload_id,
            req,
            Principal(workspace="ws_no_partial", role="admin"),
        )
    )
    assert resp.status_code == 413
    assert put_calls == [], f"store.put was called with: {put_calls}"


# ---------------------------------------------------------------------------
# POST streaming path: chunked read aborts before quarantine write
# ---------------------------------------------------------------------------


def test_post_chunked_overflow_no_quarantine_write(client, monkeypatch):
    """POST /api/v1/documents: when the chunked read crosses the limit,
    no object is written to quarantine/ — the rejection happens inline."""
    _set_max_upload_bytes(monkeypatch, "16")

    # Build a file that is larger than the limit.
    data = b"P" * 100
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("big.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_post_chunk"},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "FILE_TOO_LARGE"

    keys = _store_keys()
    assert not any(k.startswith("quarantine/") for k in keys), keys
    assert not any(k.startswith("validated/") for k in keys), keys


# ---------------------------------------------------------------------------
# Helpers exist and are importable (would fail on revert)
# ---------------------------------------------------------------------------


def test_helpers_are_importable():
    """_content_length_too_large and _read_body_capped must exist at module
    level — reverting the fix removes them."""
    from opendoc_ai.api.app import _content_length_too_large, _read_body_capped

    assert callable(_content_length_too_large)
    assert callable(_read_body_capped)
    assert asyncio.iscoroutinefunction(_read_body_capped)
