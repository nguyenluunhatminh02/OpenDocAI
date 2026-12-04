# Reconcile: dangling keys and orphan objects

After a restore (or any backup skew), a database row can point at an object
that no longer exists (**dangling key**) and an object can exist with no
database row referencing it (**orphan object**). Master Plan §20.5 requires
this reconciliation step when you do not quiesce both sides during snapshot.

The script below is a **sample** — adapt table/column names to your
schema. It is read-only: it prints findings and never deletes anything.

---

## What to check

| Direction | Tables / columns | Severity |
|---|---|---|
| DB → object (missing) | `document_versions.source_object_key` | **Critical** — original lost; document unreprocessable |
| DB → object (missing) | `artifacts.object_key` | High — derived artifact missing; re-enqueue run |
| DB → object (missing) | `processing_runs.result_key` | High — canonical result missing; re-enqueue run |
| Object → DB (missing row) | every object under `validated/` and `runs/` | Low — orphan; safe to delete after review |
| Checksum mismatch | `document_versions.sha256`, `artifacts.checksum` vs computed sha256 | High — corruption or wrong object |

---

## Sample script

Save as `docs/operations/scripts/reconcile_storage.py` (or run directly
with the repo's Python env):

```python
"""Post-restore reconciliation: dangling keys, orphan objects, checksum drift.

Read-only. Prints a report; deletes nothing.

Usage:
    PYTHONPATH=python python docs/operations/scripts/reconcile_storage.py \
        [--store-root data/objects] [--s3-endpoint ...] [--s3-bucket ...]

Requires OPENDOC_DATABASE_URL (defaults to SQLite at ./data/opendoc.db) and,
for the local store, --store-root (defaults to $OPENDOC_DATA_DIR/objects).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from sqlalchemy import select

from opendoc_ai.config import get_settings
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Artifact, DocumentVersion, ProcessingRun
from opendoc_ai.storage.local import LocalObjectStore


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_store(settings, *, store_root: Path, s3_endpoint: str | None, s3_bucket: str | None):
    if s3_bucket:
        from opendoc_ai.storage.s3 import S3ObjectStore

        return S3ObjectStore(
            s3_bucket,
            endpoint_url=s3_endpoint,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
        )
    return LocalObjectStore(store_root)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store-root", type=Path, default=None)
    parser.add_argument("--s3-endpoint", default=None)
    parser.add_argument("--s3-bucket", default=None)
    args = parser.parse_args()

    settings = get_settings()
    store_root = args.store_root or (settings.data_dir / "objects")
    store = build_store(settings, store_root=store_root,
                        s3_endpoint=args.s3_endpoint, s3_bucket=args.s3_bucket)

    init_db()

    # Collect every object key the DB references.
    referenced: dict[str, str] = {}  # key -> owner description
    dangling: list[tuple[str, str]] = []  # (key, owner)
    checksum_mismatch: list[tuple[str, str]] = []  # (key, owner)

    with get_session() as session:
        # Originals.
        for v in session.scalars(select(DocumentVersion)):
            key = v.source_object_key
            referenced[key] = f"document_version {v.id}"
            if not store.exists(key):
                dangling.append((key, f"document_version {v.id} (original)"))
            elif v.sha256:
                # Local store: verify bytes. S3 store: skip (no cheap stream hash).
                if hasattr(store, "root"):
                    path = Path(store.root) / key
                    if path.is_file() and sha256_of(path) != v.sha256:
                        checksum_mismatch.append((key, f"document_version {v.id}"))

        # Artifacts.
        for a in session.scalars(select(Artifact)):
            key = a.object_key
            referenced[key] = f"artifact {a.id} (run {a.processing_run_id}, type={a.artifact_type})"
            if not store.exists(key):
                dangling.append((key, f"artifact {a.id} run={a.processing_run_id} type={a.artifact_type}"))

        # Result keys (canonical_document pointer).
        for r in session.scalars(select(ProcessingRun)):
            if r.result_key:
                key = r.result_key
                referenced[key] = f"processing_run {r.id} result_key"
                if not store.exists(key):
                    dangling.append((key, f"processing_run {r.id} result_key"))

    # Orphan scan: objects in the store not referenced by any row.
    orphans: list[str] = []
    if hasattr(store, "root"):
        root = Path(store.root)
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file() and path.suffix != ".tmp":
                    key = str(path.relative_to(root))
                    if key not in referenced:
                        orphans.append(key)
    else:
        # S3: list via boto3 paginator (requires boto3 installed).
        try:
            import boto3  # type: ignore

            client = store._client_or_raise()
            paginator = client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=store.bucket):
                for obj in page.get("Contents", []):
                    key = obj["Key"]
                    if key not in referenced and not key.endswith(".tmp"):
                        orphans.append(key)
        except Exception as exc:  # noqa: BLE001
            print(f"warning: S3 orphan scan failed: {exc}", file=sys.stderr)

    # Report.
    print(f"store: {store.bucket if hasattr(store, 'bucket') else store.root}")
    print(f"referenced keys: {len(referenced)}")
    print()

    print(f"DANGLING KEYS (DB row -> missing object): {len(dangling)}")
    for key, owner in dangling:
        print(f"  {key}\n      owner: {owner}")
    print()

    print(f"ORPHAN OBJECTS (object -> no DB row): {len(orphans)}")
    for key in orphans:
        print(f"  {key}")
    print()

    print(f"CHECKSUM MISMATCHES: {len(checksum_mismatch)}")
    for key, owner in checksum_mismatch:
        print(f"  {key}\n      owner: {owner}")

    # Exit non-zero if critical findings exist (useful in CI/drills).
    if dangling or checksum_mismatch:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

---

## How to interpret results

- **Dangling original** (`document_version`): the file is gone. Options, in
  order of preference: restore from an object-store backup, re-upload the
  source, or mark the document `deleted` if intentionally retired. Do **not**
  delete the row silently — it is the audit trail.
- **Dangling artifact / result_key**: derived data only. Re-enqueue the run
  (see [runbook-restore.md](runbook-restore.md) §5) to regenerate.
- **Orphans**: objects with no row. If they are under `runs/` and older than
  your retention window, they are safe to delete after review. Keep a listing
  before deleting anything.
- **Checksum mismatch**: corruption or key collision. Treat as a restore
  failure and fall back to an earlier backup pair.

## Running after every restore

Wire it into the restore drill
([restore-drill-checklist.md](restore-drill-checklist.md)). A clean report
(dangling = 0, orphans = 0 after review) is the gate for "recovered".
