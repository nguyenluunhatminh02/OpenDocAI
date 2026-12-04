# ADR-004 — Schema versioning as a string, backward compatible

- **Status:** Accepted
- **Date:** 2026-12-04
- **Context:** The canonical document payload (`schemas/document.py`) ships as
  JSON on object storage and is the long-lived source of truth. Downstream
  consumers (export, review UI, RAG ingestion, eval) read it. We need a
  versioning scheme that lets the schema evolve without breaking readers that
  were built against an older version.

## Decision

1. `CanonicalDocument.schema_version` is a **non-empty string**, default
   `"1.0"`. Enforced by a Pydantic validator that rejects empty / non-string
   values. We deliberately do **not** use an integer or a `SemVer` tuple —
   the string form lets us encode policy (`"1.0"`, `"1.1-rc"`, `"2.0"`)
   without committing to a specific versioning algebra today.
2. **Additive changes are always backward compatible.** Adding a new optional
   field (e.g. a future `attributes` map on `Element`) bumps the minor
   (`1.0` -> `1.1`). Old readers ignore unknown fields (Pydantic's default
   behaviour with `extra="ignore"` on the reader side).
3. **Breaking changes bump the major** (`1.x` -> `2.0`) and require either a
   migration script that rewrites stored artifacts, or a reader that handles
   both versions behind a dispatcher.
4. The schema version travels **inside the payload**, not as a side-channel
   (filename, header, DB column). A stored JSON file is self-describing.

## Consequences

- Readers can branch on `schema_version` at the top of their parse function
  and fail loudly on unknown majors, while tolerating unknown minors.
- The eval harness and export modules can pin to a known version and upgrade
  on their own schedule.
- Cost: every schema change needs a short note in this ADR log (or a
  follow-up ADR) stating whether it is minor or major. Worth the discipline.

## Alternatives rejected

- **Integer version (`1`, `2`, ...).** Rejected: loses the ability to signal
  "additive but noteworthy" (`1.1`) vs "compatible tweak" (`1.0.1`).
- **Strict SemVer (`1.2.3`).** Rejected for MVP: we do not ship a library
  with downstream pinning needs; the third component would be noise.
- **Version in the filename / object key.** Rejected: splits truth between
  two places; a renamed key does not update the payload's own claim.
- **JSON Schema `$schema` URL.** Rejected: we do not host a public schema
  registry yet; revisit when the schema is consumed outside this repo.

## Upgrade path

When a major bump becomes necessary, write a one-shot migration that reads
`schema_version == "1.x"` artifacts, rewrites them to `"2.0"`, and re-uploads
under the same key. The `ProcessingRun.result_key` pointer is unchanged, so
no DB migration is needed.
