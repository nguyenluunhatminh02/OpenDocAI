"""Tests for the durable object-store idempotency cache."""

from __future__ import annotations

import hashlib

import pytest

from opendoc_ai.api.idempotency_store import (
    IDEMPOTENCY_PREFIX,
    IdempotencyStore,
)
from opendoc_ai.storage.local import LocalObjectStore


@pytest.fixture()
def store(tmp_path):
    return LocalObjectStore(tmp_path / "storage")


def _record_path(key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"{IDEMPOTENCY_PREFIX}{digest}.json"


def test_roundtrip_put_get(store):
    idem = IdempotencyStore(store, ttl=60)
    payload = {"status": "queued", "document_id": "doc_1", "ten": "Hóa đơn"}

    idem.put("key-1", payload)

    assert idem.get("key-1") == payload


def test_get_missing_key_returns_none(store):
    idem = IdempotencyStore(store, ttl=60)
    assert idem.get("nope") is None


def test_record_lives_under_system_prefix(store):
    idem = IdempotencyStore(store, ttl=60)
    idem.put("abc", {"x": 1})

    path = _record_path("abc")
    assert path.startswith(IDEMPOTENCY_PREFIX)
    assert store.exists(path)
    assert store.exists(f"{IDEMPOTENCY_PREFIX}_index.json")


def test_expiry_via_injected_now_deletes_record(store):
    clock = {"t": 1_000.0}
    idem = IdempotencyStore(store, ttl=30, now=lambda: clock["t"])

    idem.put("expiring", {"v": 1})
    assert idem.get("expiring") == {"v": 1}

    # Still valid just before the deadline.
    clock["t"] = 1_029.9
    assert idem.get("expiring") == {"v": 1}

    # At/past the deadline: None, and the object is gone from the store.
    clock["t"] = 1_030.0
    assert idem.get("expiring") is None
    assert not store.exists(_record_path("expiring"))


def test_put_overwrites_previous_payload(store):
    idem = IdempotencyStore(store, ttl=60)
    idem.put("k", {"v": 1})
    idem.put("k", {"v": 2})

    assert idem.get("k") == {"v": 2}


def test_prune_removes_expired_keeps_live(store):
    clock = {"t": 0.0}
    idem = IdempotencyStore(store, ttl=10, now=lambda: clock["t"])

    idem.put("old", {"v": "old"})
    clock["t"] = 5.0
    idem.put("fresh", {"v": "fresh"})

    clock["t"] = 11.0  # "old" expired (0+10), "fresh" still live (5+10)
    removed = idem.prune()

    assert removed == 1
    assert idem.get("old") is None
    assert idem.get("fresh") == {"v": "fresh"}
    assert not store.exists(_record_path("old"))
    assert store.exists(_record_path("fresh"))


def test_prune_on_empty_store_returns_zero(store):
    idem = IdempotencyStore(store, ttl=60)
    assert idem.prune() == 0


def test_default_ttl_from_settings(store, monkeypatch):
    import opendoc_ai.config as config

    monkeypatch.setenv("OPENDOC_IDEMPOTENCY_TTL_SECONDS", "123")
    config.get_settings.cache_clear()
    try:
        idem = IdempotencyStore(store)
        assert idem.ttl == 123
    finally:
        config.get_settings.cache_clear()


def test_empty_key_rejected(store):
    idem = IdempotencyStore(store, ttl=60)
    with pytest.raises(ValueError):
        idem.get("")
    with pytest.raises(ValueError):
        idem.put("", {"x": 1})


def test_non_dict_payload_rejected(store):
    idem = IdempotencyStore(store, ttl=60)
    with pytest.raises(TypeError):
        idem.put("k", ["not", "a", "dict"])  # type: ignore[arg-type]


def test_corrupt_record_treated_as_missing(store):
    idem = IdempotencyStore(store, ttl=60)
    idem.put("bad", {"v": 1})
    store.put(_record_path("bad"), b"not-json")

    assert idem.get("bad") is None
