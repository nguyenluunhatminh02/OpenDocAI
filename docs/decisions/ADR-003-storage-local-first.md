# ADR-003 — Local-first object storage

- **Status:** Accepted
- **Date:** 2026-12-04
- **Context:** Master Plan §9.2 requires an object store for source files and
  derived artifacts (canonical JSON, markdown, manifest). The codebase already
  defines an `ObjectStore` protocol in `storage/base.py` with `put`/`get`/
  `exists`/`delete`/`read_text`/`put_text`, a `LocalObjectStore` in
  `storage/local.py`, and an `S3ObjectStore` in `storage/s3.py` guarded behind
  `boto3`. Config (`config.py`) exposes `s3_endpoint`, `s3_bucket`,
  `s3_access_key`, `s3_secret_key` — all optional. When unset, the worker
  falls back to `LocalObjectStore(settings.data_dir / "objects")`.

## Decision

1. **Default storage is local disk** under `$OPENDOC_DATA_DIR/objects/`. Zero
   config, works on a laptop, works in CI, works in the Docker dev profile.
2. Keys are **opaque and server-generated** (UUIDs / run-scoped paths like
   `runs/{run_id}/{artifact_type}`). Never derive keys from user filenames —
   this avoids path traversal, encoding surprises, and collisions.
3. The `ObjectStore` protocol is the **only** storage surface the rest of the
   code touches. Pipeline, worker, and API code must not import `boto3`,
   `pathlib` storage helpers, or any backend-specific module directly.
4. S3 is opt-in: set the four `OPENDOC_S3_*` env vars and the factory picks
   `S3ObjectStore`. No code change required.

## Consequences

- New contributors can `make dev` and have a working system with no AWS
  account, no MinIO, no network.
- The canonical document artifact on object storage is the source of truth;
  the DB only holds pointers (`result_key`, `source_object_key`). This keeps
  the schema small and makes S3 migration mechanical.
- Local storage is single-node; sharing between API and worker containers
  requires a bind-mount today. Acceptable for MVP, documented in
  `docker-compose.yml`.
- No multipart upload, no presigned URLs, no lifecycle rules in MVP. Fine
  until we have real traffic.

## Alternatives rejected

- **S3-first with MinIO in docker-compose.** Rejected for MVP: MinIO is
  another service to health-check, another volume to back up, and a source
  of "works on my machine" drift. The `ObjectStore` protocol makes the swap
  trivial later.
- **Store blobs in the DB (BYTEA / BLOB).** Rejected: bloats backups, breaks
  streaming, and makes the canonical-document read path slower for no gain.
- **Hybrid (small in DB, large on disk).** Rejected: two truth sources, two
  backup strategies, two failure modes. One store, one key namespace.

## Upgrade path

To move to S3: set `OPENDOC_S3_*`, ensure the worker and API can reach the
endpoint, and re-upload existing keys (one-time script). The `ObjectStore`
contract guarantees no caller code changes.
