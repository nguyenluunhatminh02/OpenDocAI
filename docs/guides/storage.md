# Storage guide

How OpenDoc AI stores document bytes: the two object-store backends, the
key layout, quarantine → validated promotion, presigned uploads when
enabled, and what backup/restore means for each store.

Reference: Master Plan §9.2 (object storage), §13.2 (quarantine /
two-step upload), §13.4 (idempotency), §20.5 (backup/restore). Every path
mentioned is real — verify with `ls` if anything looks stale.

---

## 1. The two stores

Both implement the same protocol,
`python/opendoc_ai/storage/base.py` → `ObjectStore`
(`put` / `get` / `exists` / `delete` / `read_text` / `put_text`). Callers
never branch on backend type except for presign and for construction.

| | `LocalObjectStore` | `S3ObjectStore` |
|---|---|---|
| File | `python/opendoc_ai/storage/local.py` | `python/opendoc_ai/storage/s3.py` |
| Backend | Filesystem under a root directory | Any S3-compatible endpoint (AWS, MinIO, SeaweedFS, R2) |
| Default root | `Settings.data_dir / "objects"` → `./data/objects` | Bucket from `settings.s3_bucket` (`OPENDOC_S3_BUCKET`) |
| Dependencies | None (stdlib only) | Optional `boto3` (import-guarded) |
| Key validation | Rejects absolute paths and `..` segments; resolves under root | Same rules via `validate_object_key` (also rejects NUL, Windows drive letters) |
| Writes | Atomic-ish: write `*.tmp` then `replace` | Single `put_object` |
| Deletes | Unlinks if present | Idempotent `delete_object` (missing key is a no-op) |
| Construct | `LocalObjectStore(root)` | `S3ObjectStore(bucket, endpoint_url=..., ...)` or `S3ObjectStore.from_settings(settings)` |
| Selected when | `OPENDOC_S3_BUCKET` unset (the default) | `OPENDOC_S3_BUCKET` set and `boto3` installed |

### Honest wiring note

As of this writing, `api/app.py` and `workers/worker.py` construct a
`LocalObjectStore` directly (`_store()` / `process_one`). `S3ObjectStore`
is a fully tested protocol peer with `from_settings()` ready for wiring,
but **the API/worker entry points do not yet switch backends from
settings** — the Compose `s3` profile and `OPENDOC_S3_*` variables exist
for that path. Treat S3 as the intended production backend, not as the
currently auto-selected one. If you wire it, keep both behind
`ObjectStore` so quarantine/idempotency/presign code stays unchanged.

### Construction and guards

```python
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.storage.s3 import S3ObjectStore
from opendoc_ai.config import get_settings

local = LocalObjectStore(get_settings().data_dir / "objects")

# Raises RuntimeError if boto3 is missing and no client is injected.
s3 = S3ObjectStore.from_settings(get_settings())
# Or inject a pre-built / test client:
# s3 = S3ObjectStore("opendoc", client=my_boto3_client)
```

- Importing `opendoc_ai.storage.s3` never requires `boto3`.
- `S3ObjectStore.available` is `False` whenever `boto3` is missing,
  regardless of an injected client.
- `from_settings` raises `ValueError` if `settings.s3_bucket` is empty.

Compose (optional SeaweedFS, profile `s3` — not MinIO):

```bash
docker compose --profile s3 up --build
# .env:
#   OPENDOC_S3_ENDPOINT=http://s3:8333
#   OPENDOC_S3_BUCKET=opendoc
```

---

## 2. Key layout

Keys are opaque and **server-generated** — never derived from client
filenames (see `generate_internal_key` in
`python/opendoc_ai/storage/quarantine.py`). Layout inside the store root
(or bucket):

```
quarantine/{workspace_id}/{upload_id}/{random}[_part].{ext}
validated/{workspace_id}/{document_id}/{document_version_id}/source.{ext}
runs/{run_id}/{artifact_type}
system/idempotency/{sha256(idempotency_key)}.json
system/idempotency/_index.json
```

| Prefix | Written by | Read by | Purpose |
|---|---|---|---|
| `quarantine/` | Upload endpoints / presigned PUT | Promote (`promote_from_quarantine`) | Untrusted client bytes awaiting validation |
| `validated/` | `promote_from_quarantine` after content checks | Worker pipeline | Canonical originals — **workers only read from here** |
| `runs/` | Worker (`python/opendoc_ai/workers/worker.py`) and pipeline render path | Export / artifact API | Derived artifacts: `canonical_document`, page images (`runs/{run_id}/page_NNN.png` style keys from `pipeline.py`), etc. |
| `system/` | API (`python/opendoc_ai/api/idempotency_store.py`) | API | Durable idempotency records + TTL index |

Constants: `QUARANTINE_PREFIX = "quarantine/"`,
`VALIDATED_PREFIX = "validated/"` (quarantine module);
`IDEMPOTENCY_PREFIX = "system/idempotency/"` (idempotency store).

Example local tree under `./data/objects`:

```
data/objects/
├── quarantine/ws_1/upl_abc/…
├── validated/ws_1/doc_9/ver_2/source.pdf
├── runs/run_42/canonical_document
├── runs/run_42/page_001.png          # only if render_page_images=true
└── system/idempotency/_index.json
```

Database rows store these keys (`artifact.object_key`, `run.result_key`,
document version source key). The object is the **source of truth** for
bytes; the DB is the index. Restoring one without the other creates
dangling keys or orphans — see §5.

---

## 3. Quarantine → validated

Workflow (`python/opendoc_ai/storage/quarantine.py`, Master Plan §13.2):

1. **Land** — client upload (multipart or presigned) writes to
   `quarantine/{workspace}/{upload_id}/{random}{ext}` via
   `generate_internal_key`. The random suffix is `secrets.token_urlsafe(16)`;
   only the lowercase extension is preserved from the client filename.
2. **Validate** — `promote_from_quarantine` loads the object, runs
   `validate_upload` (magic bytes, size ≤ `max_bytes`, page cap,
   decompression-ratio bomb guards).
3. **Promote** — on success the object is moved to
   `validated/{workspace}/{document_id}/{document_version_id}/source{ext}`
   and the quarantine object is deleted.
4. **Fail closed** — on `ValidationError`, by default
   (`delete_on_failure=True`) the quarantine object is deleted so invalid
   files do not accumulate. Structural failures (`OBJECT_NOT_FOUND`,
   `INVALID_PREFIX`) raise `QuarantineError` without a silent delete of
   unrelated keys.

Workers never read `quarantine/`. Anything still under `quarantine/` is
either in-flight or abandoned; reconcile runbooks treat long-lived
quarantine objects as review candidates, not as document sources.

---

## 4. Presigned upload (when enabled)

Settings (`python/opendoc_ai/config.py`):

| Setting | Env | Default | Meaning |
|---|---|---|---|
| `presign_enabled` | `OPENDOC_PRESIGN_ENABLED` | `false` | Issue presigned-style upload URLs from the upload-session API |
| `presign_expiry_seconds` | `OPENDOC_PRESIGN_EXPIRY_SECONDS` | `900` | Lifetime of the returned URL |

Implementation: `python/opendoc_ai/storage/presign.py` →
`presign_upload(store, key=..., content_type=..., max_bytes=..., expires_in=...)`.

Rules:

- `key` **must** start with `quarantine/` (else `PresignError
  INVALID_PREFIX`).
- Returns `{upload_url, method: "PUT", headers, expires_at, max_bytes}`.
- **`LocalObjectStore`**: API-relative URL
  `/api/v1/uploads/{key}` — bytes still pass through the API process.
  This is the local-dev equivalent of a presigned URL; `max_bytes` is
  enforced by the API (413 on oversize).
- **`S3ObjectStore`**: real boto3 presigned PUT bound to bucket, key, and
  `Content-Type`. The client must send the returned headers verbatim
  (the signature covers `Content-Type`). `max_bytes` is **advisory** —
  enforce with a bucket policy / `content-length-range` or verify size
  during complete-upload validation. Requires `boto3`. **Bucket CORS
  required**: browsers PUT-ing directly to the presigned URL need a CORS
  configuration on the bucket allowing `PUT` from the web app origin(s),
  with `AllowedHeaders: *` and `ExposeHeaders: ETag` (and typically
  `HEAD`/`GET` if any client-side verification reads the object).
- Any other store type → `PresignError UNSUPPORTED_STORE`.

Production note: a true storage-side POST/PUT flow still needs the
two-step session completed against the same key (see README gap table
for §13.2). Do not point clients at raw bucket URLs without the
quarantine prefix and the complete-upload step.

---

## 5. Backup / restore implications

User-facing overview: [`docs/guides/backup-restore.md`](backup-restore.md).
Operational runbooks: [`docs/operations/`](../operations/README.md).

| Store | What to back up | How |
|---|---|---|
| `LocalObjectStore` (`./data/objects`) | Entire root directory | Volume snapshot, `rsync`, or file-level backup **together with** the DB dump |
| `S3ObjectStore` | Entire bucket (all prefixes) | Bucket versioning + replication/snapshot, or `aws s3 sync` / vendor equivalent |
| DB (Postgres/SQLite) | Rows that reference object keys | `pg_dump` / `.backup` — see [`runbook-backup.md`](../operations/runbook-backup.md) |

Implications specific to this layout:

1. **Two-sided restore is mandatory.** DB ↔ object keys must be restored
   from a consistent pair. Then run reconcile
   ([`reconcile-storage.md`](../operations/reconcile-storage.md)) for
   dangling keys, orphans under `quarantine/`/`runs/`, and checksum
   mismatches on `validated/`.
2. **Prefixes have different recoverability.**
   - `validated/` — originals; RPO matters (see
     [`rpo-rto.md`](../operations/rpo-rto.md)).
   - `runs/` — derived; can be reprocessed from `validated/` if the run
     is re-enqueued, but exports disappear until then.
   - `quarantine/` — usually not worth long retention; incomplete uploads.
   - `system/idempotency/` — TTL-bound (`idempotency_ttl_seconds`,
     default 86400 s); safe to lose across a restore window, but keep the
     prefix in the same backup as the API if you need exactly-once
     replay across instances.
3. **Local store:** back up the directory the process actually uses
   (`data_dir / "objects"`), not just `./data` siblings that may hold
   SQLite — and restore both.
4. **S3 store:** enable versioning on the bucket before first production
   write; `delete` on S3 is soft only if versioning is on. Lifecycle
   rules must not expire `validated/` on a short schedule.
5. **Restore drill:** follow
   [`restore-drill-checklist.md`](../operations/restore-drill-checklist.md)
   — recreate a known document end-to-end, not just “files exist”.

---

## 6. Test coverage honesty (moto, not a live server)

| Layer | Test file | What it proves | What it does **not** prove |
|---|---|---|---|
| Protocol + key guards (no network) | `tests/test_s3_guard.py` | boto3 import guard, key traversal rejection, protocol behavior via **in-memory fake client** | Real S3 wire protocol, IAM, eventual consistency |
| “Live” S3 path | `tests/test_s3_live.py` | Full `S3ObjectStore` + `presign_upload` through a real boto3 client against **moto** (in-memory S3 emulator); skips if `boto3`/`moto` missing | Behavior against AWS/MinIO/SeaweedFS on the network |
| Local store | `tests/test_quarantine.py`, `tests/test_presign.py`, upload flow tests | Filesystem put/get/promote/presign | — |

**Honest statement:** the S3 path is tested with **moto**, not against a
live S3-compatible server. moto emulates the API surface we call
(`put_object`, `get_object`, `head_object`, `delete_object`,
`generate_presigned_url`) well enough for unit/integration confidence,
but it does not replace a smoke test against the deployment you actually
run (e.g. SeaweedFS via `docker compose --profile s3`, or real AWS).
Before production cutover, run at least one end-to-end upload → promote →
worker read → artifact write against that endpoint, and one restore from
its backup.

Optional infra (`boto3`, `moto`) is import-guarded; tests **skip** when
absent, never fail.

---

## 7. Quick reference

| Topic | Where |
|---|---|
| Protocol | `python/opendoc_ai/storage/base.py` |
| Local backend | `python/opendoc_ai/storage/local.py` |
| S3 backend | `python/opendoc_ai/storage/s3.py` |
| Quarantine / promote | `python/opendoc_ai/storage/quarantine.py` |
| Presign | `python/opendoc_ai/storage/presign.py` |
| Idempotency keys | `python/opendoc_ai/api/idempotency_store.py` |
| Settings | `python/opendoc_ai/config.py` (`s3_*`, `presign_*`, `data_dir`) |
| Backup guide | `docs/guides/backup-restore.md` |
| Ops runbooks | `docs/operations/` |
| ADR (local-first, S3 optional) | `docs/guides/contributing.md` → ADR-003 |
