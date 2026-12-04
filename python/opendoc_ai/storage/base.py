"""Object storage abstraction (Master Plan §9.2).

Keys are opaque and server-generated; never derive them from user filenames.
The canonical document artifact on object storage is the source of truth.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ObjectStore(Protocol):
    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        """Store bytes under ``key``; return the key."""
        ...

    def get(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...

    def read_text(self, key: str, encoding: str = "utf-8") -> str: ...

    def put_text(self, key: str, text: str, *, content_type: str = "text/plain; charset=utf-8") -> str: ...
