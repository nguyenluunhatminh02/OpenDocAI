"""Idempotency-Key behaviour in the API layer (scoping, TTL, reservation).

Covers the three fixes in ``opendoc_ai.api.app``:
  * cache keys are scoped by workspace + method + path (no cross-endpoint /
    cross-workspace replay);
  * the in-process cache honours ``expires_at`` (no immortal fallback);
  * ``_idem_begin`` reserves the key atomically so a concurrent duplicate
    gets 409 instead of a second document.
"""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_app():
    """Freshly reloaded app module with a clean in-process cache."""
    import opendoc_ai.api.app as mod

    importlib.reload(mod)
    mod._IDEMPOTENCY_CACHE.clear()
    yield mod
    mod._IDEMPOTENCY_CACHE.clear()


@pytest.fixture()
def client(api_app, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_ENABLED", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    with TestClient(api_app.app) as c:
        yield c

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    api_app._IDEMPOTENCY_CACHE.clear()


@pytest.fixture()
def cache_only(api_app, monkeypatch):
    """In-process cache only: durable store disabled so tests stay hermetic."""
    monkeypatch.setattr(api_app, "_idempotency_store", lambda: None)
    return api_app


class _Req:
    """Minimal Request stand-in for _idem_scope (method + url.path only)."""

    def __init__(self, method: str = "POST", path: str = "/api/v1/documents"):
        self.method = method
        self.url = type("U", (), {"path": path})()


# ---------------------------------------------------------------------------
# Unit: key scoping
# ---------------------------------------------------------------------------


def test_scoped_key_differs_by_workspace_method_path(cache_only):
    mod = cache_only
    client_key = "same-client-key"

    base = mod._idem_scope("ws_a", _Req("POST", "/api/v1/documents"), client_key)
    other_ws = mod._idem_scope("ws_b", _Req("POST", "/api/v1/documents"), client_key)
    other_path = mod._idem_scope("ws_a", _Req("POST", "/api/v1/documents/doc_1/process"), client_key)
    other_method = mod._idem_scope("ws_a", _Req("GET", "/api/v1/documents"), client_key)

    assert len({base, other_ws, other_path, other_method}) == 4

    # Each composition is a distinct cache entry: putting under one must not
    # make the others a hit.
    mod._idem_put(base, {"document_id": "doc_a"})
    assert mod._idem_begin(other_ws)[0] == "reserved"
    assert mod._idem_begin(other_path)[0] == "reserved"
    assert mod._idem_begin(other_method)[0] == "reserved"
    assert mod._idem_begin(base) == ("hit", {"document_id": "doc_a"})


def test_scope_mismatch_does_not_replay_upload_on_reprocess(cache_only):
    """Same client key: upload-scoped put must not satisfy a reprocess begin."""
    mod = cache_only
    client_key = "cross-endpoint-key"
    upload_req = _Req("POST", "/api/v1/documents")
    reprocess_req = _Req("POST", "/api/v1/documents/doc_x/process")

    upload_key = mod._idem_scope("ws_a", upload_req, client_key)
    reprocess_key = mod._idem_scope("ws_a", reprocess_req, client_key)
    assert upload_key != reprocess_key

    mod._idem_put(upload_key, {"document_id": "doc_x", "status": "queued"})
    status, payload = mod._idem_begin(reprocess_key)
    assert status == "reserved"
    assert payload is None


# ---------------------------------------------------------------------------
# Unit: TTL / cache expiry
# ---------------------------------------------------------------------------


def test_cache_entry_expires(cache_only, monkeypatch):
    mod = cache_only
    key = "ws_a|POST|/api/v1/documents|ttl-key"
    mod._idem_put(key, {"document_id": "doc_ttl"})
    assert mod._idem_get(key) is not None
    assert key in mod._IDEMPOTENCY_CACHE
    assert isinstance(mod._IDEMPOTENCY_CACHE[key].get("expires_at"), (int, float))

    # Inject an expired lease; the next read must drop the entry.
    mod._IDEMPOTENCY_CACHE[key]["expires_at"] = time.time() - 1
    assert mod._idem_get(key) is None
    assert key not in mod._IDEMPOTENCY_CACHE


def test_warm_from_durable_stamps_expires_at(api_app, monkeypatch):
    """A durable hit warms the local cache with a fresh TTL lease."""
    mod = api_app

    class _FakeDurable:
        def get(self, key):
            return {"document_id": "doc_durable"}

        def put(self, key, payload):  # pragma: no cover - not used here
            raise AssertionError("put must not run in this test")

    monkeypatch.setattr(mod, "_idempotency_store", lambda: _FakeDurable())

    payload = mod._idem_get("durable-key")
    assert payload == {"document_id": "doc_durable"}
    entry = mod._IDEMPOTENCY_CACHE["durable-key"]
    assert entry.get("payload") == payload
    assert entry["expires_at"] > time.time()


def test_in_progress_marker_is_not_a_hit(cache_only):
    mod = cache_only
    key = "ws_a|POST|/api/v1/documents|marker"
    mod._IDEMPOTENCY_CACHE[key] = {"in_progress": True, "expires_at": time.time() + 60}
    assert mod._idem_get(key) is None


# ---------------------------------------------------------------------------
# Unit: reservation lifecycle
# ---------------------------------------------------------------------------


def test_concurrent_duplicate_busy(cache_only):
    mod = cache_only
    key = "ws_a|POST|/api/v1/documents|dup"

    assert mod._idem_begin(key) == ("reserved", None)
    assert mod._idem_begin(key) == ("busy", None)

    mod._idem_put(key, {"document_id": "doc_dup", "status": "queued"})
    assert mod._idem_begin(key) == ("hit", {"document_id": "doc_dup", "status": "queued"})


def test_release_on_failure(cache_only):
    mod = cache_only
    key = "ws_a|POST|/api/v1/documents|fail"

    assert mod._idem_begin(key) == ("reserved", None)
    mod._idem_release(key)
    # Failed request must not brick the key: a retry can reserve again.
    assert mod._idem_begin(key) == ("reserved", None)
    mod._idem_release(key)


def test_release_does_not_drop_completed_payload(cache_only):
    mod = cache_only
    key = "ws_a|POST|/api/v1/documents|done"
    mod._idem_put(key, {"document_id": "doc_done"})
    mod._idem_release(key)  # must be a no-op: entry is a payload, not a marker
    assert mod._idem_begin(key) == ("hit", {"document_id": "doc_done"})


# ---------------------------------------------------------------------------
# API: 409 while a reservation is held
# ---------------------------------------------------------------------------


def test_api_409_when_in_progress(client, api_app):
    workspace = "ws_idem_busy"
    scoped = f"{workspace}|POST|/api/v1/documents|busy-key"
    api_app._IDEMPOTENCY_CACHE[scoped] = {
        "in_progress": True,
        "expires_at": time.time() + 60,
    }

    before = client.get(
        "/api/v1/documents", headers={"X-Workspace": workspace}
    ).json()
    before_total = before.get("total", len(before.get("items", [])))

    data = (FIXTURES / "simple.pdf").read_bytes()
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": workspace, "Idempotency-Key": "busy-key"},
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "idempotency_in_progress"

    after = client.get(
        "/api/v1/documents", headers={"X-Workspace": workspace}
    ).json()
    after_total = after.get("total", len(after.get("items", [])))
    assert after_total == before_total, "409 must not create a document"
    # Reservation is still held (we never completed nor released it).
    assert scoped in api_app._IDEMPOTENCY_CACHE


# ---------------------------------------------------------------------------
# API: replay within one scope; isolation across scopes
# ---------------------------------------------------------------------------


def test_api_same_key_same_scope_replays(client):
    workspace = "ws_idem_replay"
    data = (FIXTURES / "simple.pdf").read_bytes()
    headers = {"X-Workspace": workspace, "Idempotency-Key": "replay-key"}

    first = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=headers,
    )
    assert first.status_code == 202, first.text
    first_doc = first.json()["document_id"]

    second = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers=headers,
    )
    assert second.status_code == 202, second.text
    assert second.json()["document_id"] == first_doc

    listing = client.get("/api/v1/documents", headers={"X-Workspace": workspace}).json()
    total = listing.get("total", len(listing.get("items", [])))
    assert total == 1, "replayed request must not create a second document"


def test_api_same_key_different_workspace_no_replay(client):
    data = (FIXTURES / "simple.pdf").read_bytes()
    key = "shared-client-key"

    r1 = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_idem_x", "Idempotency-Key": key},
    )
    assert r1.status_code == 202, r1.text

    r2 = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": "ws_idem_y", "Idempotency-Key": key},
    )
    assert r2.status_code == 202, r2.text
    assert r1.json()["document_id"] != r2.json()["document_id"]


def test_api_reprocess_uses_separate_scope_from_upload(client):
    """A completed upload replay must not satisfy POST .../process."""
    workspace = "ws_idem_paths"
    data = (FIXTURES / "simple.pdf").read_bytes()
    key = "path-key"

    up = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": workspace, "Idempotency-Key": key},
    )
    assert up.status_code == 202, up.text
    doc_id = up.json()["document_id"]

    # Same client key on the reprocess endpoint: must NOT replay the upload
    # payload (different method+path scope) — it should actually reprocess.
    rp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"X-Workspace": workspace, "Idempotency-Key": key},
    )
    assert rp.status_code == 202, rp.text
    body = rp.json()
    assert "processing_run_id" in body
    assert body.get("document_id") is None or body["document_id"] == doc_id
    # Reprocess result shape has no document_id; upload replay would have one.
    assert "document_id" not in body, body
