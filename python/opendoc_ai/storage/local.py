"""Filesystem-backed object store for local/self-hosted runs."""

from __future__ import annotations

from pathlib import Path


class LocalObjectStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # Prevent path traversal: reject absolute paths and ".." segments.
        rel = Path(key)
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"invalid object key: {key!r}")
        path = (self.root / rel).resolve()
        if not str(path).startswith(str(self.root.resolve())):
            raise ValueError(f"object key escapes storage root: {key!r}")
        return path

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return key

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            path.unlink()

    def read_text(self, key: str, encoding: str = "utf-8") -> str:
        return self.get(key).decode(encoding)

    def put_text(self, key: str, text: str, *, content_type: str = "text/plain; charset=utf-8") -> str:
        return self.put(key, text.encode("utf-8"), content_type=content_type)
