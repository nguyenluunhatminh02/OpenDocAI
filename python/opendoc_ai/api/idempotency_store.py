"""Durable idempotency records backed by the object store (Master Plan §13.4).

Records live under ``system/idempotency/<sha256(key)>.json`` with a TTL
(``Settings.idempotency_ttl_seconds`` / ``OPENDOC_IDEMPOTENCY_TTL_SECONDS``).
Unlike the in-process cache in :mod:`opendoc_ai.api.app`, these survive
process restarts and are shared by every worker/API instance that points at
the same object store.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Callable

from opendoc_ai.config import get_settings
from opendoc_ai.storage.base import ObjectStore

IDEMPOTENCY_PREFIX = "system/idempotency/"
_INDEX_KEY = f"{IDEMPOTENCY_PREFIX}_index.json"
_JSON_CONTENT_TYPE = "application/json"


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _record_key(key: str) -> str:
    return f"{IDEMPOTENCY_PREFIX}{_hash_key(key)}.json"


class IdempotencyStore:
    """JSON idempotency records stored durably in an :class:`ObjectStore`."""

    def __init__(
        self,
        store: ObjectStore,
        ttl: int | None = None,
        *,
        now: Callable[[], float] | None = None,
    ) -> None:
        if ttl is None:
            ttl = get_settings().idempotency_ttl_seconds
        if ttl <= 0:
            raise ValueError("ttl must be a positive number of seconds")
        self._store = store
        self._ttl = int(ttl)
        self._now: Callable[[], float] = now if now is not None else time.time

    @property
    def ttl(self) -> int:
        return self._ttl

    def get(self, key: str) -> dict[str, Any] | None:
        """Return the payload for ``key``, or None if missing/expired.

        An expired record is deleted from the store (and the key index) as a
        side effect of the read. In-progress markers are not returned as payloads.
        """

        if not key:
            raise ValueError("idempotency key must be non-empty")

        object_key = _record_key(key)
        if not self._store.exists(object_key):
            return None

        record = self._load_record(object_key)
        if record is None:
            self._delete(object_key, key)
            return None

        if self._is_expired(record):
            self._delete(object_key, key)
            return None

        # In-progress markers are not completed payloads
        if record.get("in_progress"):
            return None

        payload = record.get("payload")
        return payload if isinstance(payload, dict) else None

    def begin(self, key: str) -> str:
        """Atomically reserve ``key`` for in-progress work.

        Returns one of:
          * ``"reserved"`` — caller owns the reservation and must either
            ``put`` the result or ``release`` on failure.
          * ``"busy"`` — another request holds an active in-progress reservation.
          * ``"hit"`` — a completed payload already exists for this key.

        The reservation is durable: a second replica calling ``begin`` on the
        same store will see ``"busy"`` while the first request is in flight.
        """

        if not key:
            raise ValueError("idempotency key must be non-empty")

        object_key = _record_key(key)

        # Check for existing record
        if self._store.exists(object_key):
            record = self._load_record(object_key)
            if record is None:
                self._delete(object_key, key)
            elif self._is_expired(record):
                self._delete(object_key, key)
            elif record.get("in_progress"):
                return "busy"
            else:
                payload = record.get("payload")
                if isinstance(payload, dict):
                    return "hit"
                # Corrupt record without a payload: drop and re-reserve.
                self._delete(object_key, key)

        # Write in-progress marker
        now = self._now()
        record = {
            "key": key,
            "created_at": now,
            "expires_at": now + self._ttl,
            "in_progress": True,
        }
        body = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        if not self._put_if_absent(object_key, body):
            # Lost the create race: classify the winner's record.
            rival = self._load_record(object_key)
            if rival is None:
                # Winner vanished (deleted/expired) — claim with a normal put.
                self._store.put(object_key, body, content_type=_JSON_CONTENT_TYPE)
                self._index_add(key)
                return "reserved"
            if self._is_expired(rival):
                self._delete(object_key, key)
                self._store.put(object_key, body, content_type=_JSON_CONTENT_TYPE)
                self._index_add(key)
                return "reserved"
            if rival.get("in_progress"):
                return "busy"
            payload = rival.get("payload")
            if isinstance(payload, dict):
                return "hit"
            self._delete(object_key, key)
            self._store.put(object_key, body, content_type=_JSON_CONTENT_TYPE)
            self._index_add(key)
            return "reserved"

        self._index_add(key)
        return "reserved"

    def release(self, key: str) -> None:
        """Release an in-progress reservation (delete the marker if present).

        Only removes the entry when it is still an in-progress marker, so a
        concurrent completion payload is never discarded.
        """

        if not key:
            return

        object_key = _record_key(key)
        if not self._store.exists(object_key):
            return

        record = self._load_record(object_key)
        if record is not None and record.get("in_progress"):
            self._delete(object_key, key)

    def _put_if_absent(self, object_key: str, body: bytes) -> bool:
        """Create ``object_key`` only when absent; return True if created.

        Prefers a true exclusive create (local filesystem ``O_EXCL``) so two
        replicas cannot both observe a miss and both write a reservation.
        Falls back to exists-check-then-put when the backend has no exclusive
        primitive (best effort; sequential callers still serialize correctly).
        """

        # LocalObjectStore exposes ``_path`` — use O_CREAT|O_EXCL for atomicity.
        path_fn = getattr(self._store, "_path", None)
        if callable(path_fn):
            try:
                path = path_fn(object_key)
                path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, body)
                finally:
                    os.close(fd)
                return True
            except FileExistsError:
                return False
            except OSError:
                # Fall through to the generic path (e.g. odd filesystem).
                pass

        # Optional protocol extension: put_if_absent(...) -> bool
        put_if_absent = getattr(self._store, "put_if_absent", None)
        if callable(put_if_absent):
            try:
                return bool(put_if_absent(object_key, body, content_type=_JSON_CONTENT_TYPE))
            except TypeError:
                try:
                    return bool(put_if_absent(object_key, body))
                except Exception:
                    return False
            except Exception:
                return False

        # Best-effort fallback: exists-check then put.
        if self._store.exists(object_key):
            return False
        self._store.put(object_key, body, content_type=_JSON_CONTENT_TYPE)
        return True

    def put(self, key: str, payload: dict[str, Any]) -> None:
        """Store ``payload`` under ``key`` with the configured TTL."""

        if not key:
            raise ValueError("idempotency key must be non-empty")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a JSON object (dict)")

        now = self._now()
        record = {
            "key": key,
            "created_at": now,
            "expires_at": now + self._ttl,
            "payload": payload,
        }
        body = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._store.put(_record_key(key), body, content_type=_JSON_CONTENT_TYPE)
        self._index_add(key)

    def prune(self) -> int:
        """Delete expired or unreadable records; return how many were removed."""

        removed = 0
        for key in self._load_index():
            object_key = _record_key(key)
            if not self._store.exists(object_key):
                self._index_remove(key)
                continue
            record = self._load_record(object_key)
            if record is None or self._is_expired(record):
                self._delete(object_key, key)
                removed += 1
        return removed

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _load_record(self, object_key: str) -> dict[str, Any] | None:
        try:
            data = json.loads(self._store.get(object_key).decode("utf-8"))
        except (OSError, ValueError, TypeError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _is_expired(self, record: dict[str, Any]) -> bool:
        expires_at = record.get("expires_at")
        if not isinstance(expires_at, (int, float)):
            return True
        return self._now() >= float(expires_at)

    def _delete(self, object_key: str, key: str) -> None:
        try:
            self._store.delete(object_key)
        except OSError:
            pass
        self._index_remove(key)

    def _load_index(self) -> list[str]:
        if not self._store.exists(_INDEX_KEY):
            return []
        try:
            data = json.loads(self._store.get(_INDEX_KEY).decode("utf-8"))
        except (OSError, ValueError, TypeError, UnicodeDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [k for k in data if isinstance(k, str) and k]

    def _save_index(self, keys: list[str]) -> None:
        # De-duplicate while preserving insertion order.
        seen: set[str] = set()
        unique: list[str] = []
        for k in keys:
            if k not in seen:
                seen.add(k)
                unique.append(k)
        body = json.dumps(unique, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._store.put(_INDEX_KEY, body, content_type=_JSON_CONTENT_TYPE)

    def _index_add(self, key: str) -> None:
        keys = self._load_index()
        if key not in keys:
            keys.append(key)
            self._save_index(keys)

    def _index_remove(self, key: str) -> None:
        keys = self._load_index()
        if key in keys:
            keys.remove(key)
            self._save_index(keys)
