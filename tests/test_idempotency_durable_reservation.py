"""Durable idempotency reservation (cross-replica).

Regression for: idempotency reservation was process-local only; the durable
store only wrote completed payloads, so a second replica missed the in-flight
request and started a duplicate.

Covers:
  * ``IdempotencyStore.begin`` reserves atomically; a second store instance
    (simulating another replica on the same object store) sees busy.
  * ``release`` clears only in-progress markers, never completed payloads.
  * ``_idem_begin`` consults the durable store after a durable miss so a
    cleared local cache (other replica) still returns busy.
  * ``_idem_release`` releases the durable reservation taken by this process.
"""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest

from opendoc_ai.api.idempotency_store import IdempotencyStore
from opendoc_ai.storage.local import LocalObjectStore

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def object_store(tmp_path):
    return LocalObjectStore(tmp_path / "storage")


# ---------------------------------------------------------------------------
# Store-level: reservation prevents second begin (replica B)
# ---------------------------------------------------------------------------


def test_store_begin_reserves_then_second_begin_busy(object_store):
    """First begin reserves; a second IdempotencyStore on the same object
    store (another replica) must see busy, not reserve again."""

    replica_a = IdempotencyStore(object_store, ttl=60)
    replica_b = IdempotencyStore(object_store, ttl=60)

    assert replica_a.begin("shared-key") == "reserved"
    # Replica B: same durable store, empty process-local state.
    assert replica_b.begin("shared-key") == "busy"
    # Still busy on retry while the reservation is live.
    assert replica_b.begin("shared-key") == "busy"
    assert replica_a.begin("shared-key") == "busy"


def test_store_release_allows_second_begin(object_store):
    replica_a = IdempotencyStore(object_store, ttl=60)
    replica_b = IdempotencyStore(object_store, ttl=60)

    assert replica_a.begin("k") == "reserved"
    replica_a.release("k")
    assert replica_b.begin("k") == "reserved"
    replica_b.release("k")


def test_store_put_completes_then_begin_is_hit(object_store):
    replica_a = IdempotencyStore(object_store, ttl=60)
    replica_b = IdempotencyStore(object_store, ttl=60)

    assert replica_a.begin("done") == "reserved"
    replica_a.put("done", {"document_id": "doc_1"})

    assert replica_b.begin("done") == "hit"
    assert replica_b.get("done") == {"document_id": "doc_1"}


def test_store_get_ignores_in_progress_marker(object_store):
    idem = IdempotencyStore(object_store, ttl=60)
    assert idem.begin("wip") == "reserved"
    # In-progress is not a completed payload.
    assert idem.get("wip") is None


def test_store_release_does_not_drop_completed_payload(object_store):
    idem = IdempotencyStore(object_store, ttl=60)
    idem.put("keep", {"document_id": "doc_keep"})
    idem.release("keep")  # no-op: payload, not a marker
    assert idem.get("keep") == {"document_id": "doc_keep"}
    assert idem.begin("keep") == "hit"


def test_store_begin_empty_key_rejected(object_store):
    idem = IdempotencyStore(object_store, ttl=60)
    with pytest.raises(ValueError):
        idem.begin("")


# ---------------------------------------------------------------------------
# App-level: _idem_begin uses durable reservation after durable miss
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_app():
    import opendoc_ai.api.app as mod

    importlib.reload(mod)
    mod._IDEMPOTENCY_CACHE.clear()
    yield mod
    mod._IDEMPOTENCY_CACHE.clear()


@pytest.fixture()
def durable_app(api_app, tmp_path, monkeypatch):
    """App with a real durable IdempotencyStore on tmp_path object storage."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    monkeypatch.delenv("OPENDOC_RATE_LIMIT_ENABLED", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    yield api_app

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    api_app._IDEMPOTENCY_CACHE.clear()


def test_idem_begin_second_replica_sees_busy(durable_app):
    """Clearing the process-local cache (other replica) must still be busy
    because the durable store holds the in-progress reservation."""
    mod = durable_app
    key = "ws|POST|/api/v1/documents|replica-busy"

    assert mod._idem_begin(key) == ("reserved", None)

    # Simulate replica B: empty local cache, same durable object store.
    mod._IDEMPOTENCY_CACHE.clear()
    status, payload = mod._idem_begin(key)
    assert status == "busy"
    assert payload is None

    # Replica A completes; replica B then gets the hit.
    mod._IDEMPOTENCY_CACHE.clear()
    mod._idem_put(key, {"document_id": "doc_replica"})
    mod._IDEMPOTENCY_CACHE.clear()
    status, payload = mod._idem_begin(key)
    assert status == "hit"
    assert payload == {"document_id": "doc_replica"}


def test_idem_release_clears_durable_reservation(durable_app):
    mod = durable_app
    key = "ws|POST|/api/v1/documents|release-durable"

    assert mod._idem_begin(key) == ("reserved", None)
    # Marker must be tagged durable so release knows to clear the store.
    assert mod._IDEMPOTENCY_CACHE[key]["durable"] is True

    mod._idem_release(key)
    assert key not in mod._IDEMPOTENCY_CACHE

    # Another replica can reserve again after release.
    mod._IDEMPOTENCY_CACHE.clear()
    assert mod._idem_begin(key) == ("reserved", None)
    mod._idem_release(key)


def test_idem_begin_without_store_still_reserves_locally(api_app, monkeypatch):
    """Process-local fast path remains when the durable store is disabled."""
    mod = api_app
    monkeypatch.setattr(mod, "_idempotency_store", lambda: None)
    key = "ws|POST|/api/v1/documents|local-only"

    assert mod._idem_begin(key) == ("reserved", None)
    assert mod._idem_begin(key) == ("busy", None)
    mod._idem_release(key)
    assert mod._idem_begin(key) == ("reserved", None)
    mod._idem_release(key)
