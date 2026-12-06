"""Regression tests for idempotency fix (P1-idempotency).

These tests verify behaviors that were broken before the fix:
  * Cache entries have TTL expiry (no immortal fallback)
  * Reservation mechanism prevents concurrent duplicates
  * Release only removes in-progress markers, not completed payloads
  * Validation failures release reservations
  * Expired entries can be re-reserved
"""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"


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


# ---------------------------------------------------------------------------
# Regression: cache entry structure changed from bare payload to {payload, expires_at}
# ---------------------------------------------------------------------------


def test_cache_entry_has_expires_at_field(cache_only):
    """Pre-fix: cache stored bare payloads. Post-fix: {payload, expires_at}."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|struct-key"
    mod._idem_put(key, {"document_id": "doc_struct"})

    entry = mod._IDEMPOTENCY_CACHE[key]
    # Pre-fix would have stored the dict directly; post-fix wraps it
    assert isinstance(entry, dict)
    assert "payload" in entry
    assert "expires_at" in entry
    assert entry["payload"] == {"document_id": "doc_struct"}
    assert isinstance(entry["expires_at"], (int, float))


def test_idem_get_returns_payload_not_wrapper(cache_only):
    """_idem_get must return the payload dict, not the wrapper with expires_at."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|get-key"
    mod._idem_put(key, {"document_id": "doc_get", "status": "queued"})

    result = mod._idem_get(key)
    # Must return the payload, not the wrapper
    assert result == {"document_id": "doc_get", "status": "queued"}
    assert "expires_at" not in result


# ---------------------------------------------------------------------------
# Regression: expired entries can be re-reserved
# ---------------------------------------------------------------------------


def test_expired_entry_can_be_re_reserved(cache_only):
    """Pre-fix: expired entries were immortal. Post-fix: they expire and can be reused."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|expire-key"

    # Put a completed payload
    mod._idem_put(key, {"document_id": "doc_old"})
    assert mod._idem_get(key) is not None

    # Expire it
    mod._IDEMPOTENCY_CACHE[key]["expires_at"] = time.time() - 1

    # _idem_get must drop the expired entry
    assert mod._idem_get(key) is None
    assert key not in mod._IDEMPOTENCY_CACHE

    # _idem_begin must be able to reserve it again
    status, payload = mod._idem_begin(key)
    assert status == "reserved"
    assert payload is None


def test_begin_drops_expired_in_progress_marker(cache_only):
    """An expired in-progress marker must be droppable so the key can be reused."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|stale-marker"

    # Simulate a stale in-progress marker from a crashed request
    mod._IDEMPOTENCY_CACHE[key] = {
        "in_progress": True,
        "expires_at": time.time() - 10,  # expired
    }

    # _idem_begin must drop the expired marker and reserve successfully
    status, payload = mod._idem_begin(key)
    assert status == "reserved"
    assert payload is None

    # The new marker must be fresh
    entry = mod._IDEMPOTENCY_CACHE[key]
    assert entry["in_progress"] is True
    assert entry["expires_at"] > time.time()


# ---------------------------------------------------------------------------
# Regression: release only removes in-progress markers
# ---------------------------------------------------------------------------


def test_release_ignores_completed_payload(cache_only):
    """Pre-fix: no release mechanism. Post-fix: release must not drop completed payloads."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|done-key"

    # Complete a request
    mod._idem_put(key, {"document_id": "doc_done", "status": "queued"})

    # Release must be a no-op on a completed payload
    mod._idem_release(key)

    # The payload must still be retrievable
    result = mod._idem_get(key)
    assert result == {"document_id": "doc_done", "status": "queued"}


def test_release_removes_in_progress_marker(cache_only):
    """_idem_release must remove in-progress markers so the key can be reused."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|marker-key"

    # Reserve the key
    status, _ = mod._idem_begin(key)
    assert status == "reserved"
    assert key in mod._IDEMPOTENCY_CACHE
    assert mod._IDEMPOTENCY_CACHE[key]["in_progress"] is True

    # Release must remove the marker
    mod._idem_release(key)
    assert key not in mod._IDEMPOTENCY_CACHE

    # The key must be reservable again
    status, _ = mod._idem_begin(key)
    assert status == "reserved"


# ---------------------------------------------------------------------------
# Regression: concurrent duplicate gets busy,︎ not reserved
# ---------------------------------------------------------------------------


def test_concurrent_begin_returns_busy(cache_only):
    """Pre-fix: no reservation. Post-fix: second begin returns busy."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|dup-key"

    # First request reserves
    status1, _ = mod._idem_begin(key)
    assert status1 == "reserved"

    # Second request must get busy
    status2, payload2 = mod._idem_begin(key)
    assert status2 == "busy"
    assert payload2 is None

    # Complete the first request
    mod._idem_put(key, {"document_id": "doc_dup"})

    # Now both see the hit
    status3, payload3 = mod._idem_begin(key)
    assert status3 == "hit"
    assert payload3 == {"document_id": "doc_dup"}


def test_busy_entry_is_not_a_hit(cache_only):
    """An in-progress marker must not be returned as a hit."""
    mod = cache_only
    key = "ws|POST|/api/v1/documents|busy-marker"

    # Reserve
    mod._idem_begin(key)
    assert key in mod._IDEMPOTENCY_CACHE
    assert mod._IDEMPOTENCY_CACHE[key]["in_progress"] is True

    # _idem_get must return None for an in-progress marker
    assert mod._idem_get(key) is None


# ---------------------------------------------------------------------------
# Regression: validation failures release reservations
# ---------------------------------------------------------------------------


def test_validation_error_releases_reservation(client, api_app):
    """Pre-fix: no reservation to release. Post-fix: validation errors must release."""
    workspace = "ws_validation_fail"
    key = "validation-key"

    # Upload an invalid file (not a PDF)
    data = b"not a pdf file"
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("invalid.txt", data, "text/plain")},
        headers={"X-Workspace": workspace, "Idempotency-Key": key},
    )

    # Must fail validation
    assert resp.status_code in (415, 422), resp.text

    # The reservation must be released so the key can be reused
    scoped = f"{workspace}|POST|/api/v1/documents|{key}"
    assert scoped not in api_app._IDEMPOTENCY_CACHE


def test_file_too_large_releases_reservation(client, api_app, monkeypatch):
    """Upload size limit must release the reservation."""
    workspace = "ws_size_limit"
    key = "size-key"

    # Set a tiny upload limit
    monkeypatch.setenv("OPENDOC_MAX_UPLOAD_BYTES", "100")

    import opendoc_ai.config as config
    config.get_settings.cache_clear()

    # Upload a file that exceeds the limit
    data = b"x" * 200
    resp = client.post(
        "/api/v1/documents",
        files={"file": ("large.pdf", data, "application/pdf")},
        headers={"X-Workspace": workspace, "Idempotency-Key": key},
    )

    # Must fail with 413
    assert resp.status_code == 413, resp.text

    # The reservation must be released
    scoped = f"{workspace}|POST|/api/v1/documents|{key}"
    assert scoped not in api_app._IDEMPOTENCY_CACHE


# ---------------------------------------------------------------------------
# Regression: reprocess endpoint has same idempotency behavior
# ---------------------------------------------------------------------------


def test_reprocess_busy_returns_409(client, api_app):
    """Reprocess must return 409 when a duplicate is in progress."""
    workspace = "ws_reprocess_busy"

    # First upload a document
    data = (FIXTURES / "simple.pdf").read_bytes()
    upload = client.post(
        "/api/v1/documents",
        files={"file": ("simple.pdf", data, "application/pdf")},
        headers={"X-Workspace": workspace},
    )
    assert upload.status_code == 202
    doc_id = upload.json()["document_id"]

    # Reserve the reprocess key
    key = "reprocess-key"
    scoped = f"{workspace}|POST|/api/v1/documents/{doc_id}/process|{key}"
    api_app._IDEMPOTENCY_CACHE[scoped] = {
        "in_progress": True,
        "expires_at": time.time() + 60,
    }

    # Second reprocess must get 409
    resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"X-Workspace": workspace, "Idempotency-Key": key},
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "idempotency_in_progress"


def test_reprocess_not_found_releases_reservation(client, api_app):
    """Reprocess on a non-existent document must release the reservation."""
    workspace = "ws_reprocess_404"
    key = "notfound-key"

    resp = client.post(
        "/api/v1/documents/doc_nonexistent/process",
        headers={"X-Workspace": workspace, "Idempotency-Key": key},
    )

    # Must fail with 404
    assert resp.status_code == 404, resp.text

    # The reservation must be released
    scoped = f"{workspace}|POST|/api/v1/documents/doc_nonexistent/process|{key}"
    assert scoped not in api_app._IDEMPOTENCY_CACHE
