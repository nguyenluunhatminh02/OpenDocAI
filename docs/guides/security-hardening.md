# Security hardening guide

> Reference: Master Plan §17 (Security, privacy and trust). This guide is an
> honest map of what OpenDoc AI protects today, what it does not, and how to
> enable each control. Every file path mentioned is real — verify with
> `ls` if anything looks stale.

---

## 1. Threat model summary (§17.1)

Document parsing is the attack surface. The threats we design against:

| Threat | Where it shows up | Mitigation in this repo |
|---|---|---|
| Fake MIME / wrong extension | Upload endpoint | `allowed_extensions` + magic-byte validation in `api/app.py` |
| Parser vulnerability (PDF, image) | Worker pipeline | `security/sandbox.py` — `run_with_limits` per job |
| Malicious PDF / embedded scripts | Parser | Parser extracts only; never executes embedded content |
| Decompression / ZIP bomb | Upload | `max_upload_bytes` (default 50 MB), `max_pages` (default 300) |
| Huge page count / raster dimension | Render | `render_dpi` cap, `max_pages` |
| Path traversal / overwrite | Object store keys | `security/sandbox.py` — `validate_object_key` |
| Storage exhaustion | Multi-tenant | `api/quota.py` — `enforce_quota`, `OPENDOC_QUOTA_BYTES_PER_WORKSPACE` |
| Cross-tenant data access (IDOR) | Every document query | `api/authz.py` scopes by workspace resolved from API key, never from body |
| Prompt injection in document text | LLM extraction (`kie/`) | LLM output is schema-constrained; document text never changes system prompt |
| Secret leak via logs / traces | Observability | `observability/logging.py` redaction + `security/secrets.py` — `redact()` |
| Credential in compose / source | Deployment | `security/secrets.py` — `load_secret` / `require_secret` with Docker-secrets pattern |

---

## 2. Upload checklist (§17.2)

Before enabling a new MIME type or raising a limit, walk this list:

1. Allowlist extension in `Settings.allowed_extensions` (`python/opendoc_ai/config.py`).
2. Validate MIME **and** magic bytes in the upload handler — never trust `Content-Type` alone.
3. Enforce `max_upload_bytes` (default 50 MB) and `max_pages` (default 300).
4. Cap raster dimensions and DPI (`render_dpi`, default 200).
5. Generate a random internal object key; never use the client filename.
6. Store objects outside the web root; the API serves them through signed or
   authenticated routes only.
7. Run the parser inside `run_with_limits` (see §4) so a crash cannot take
   down the worker.
8. Reject archives if you do not parse them — there is no archive handler
   today, so any archive upload should be refused at validation.
9. Wire `enforce_quota` from `python/opendoc_ai/api/quota.py` before accepting
   the body.
10. Log the upload as an audit event (`python/opendoc_ai/api/audit.py`).

---

## 3. Sandbox — what `run_with_limits` does and does NOT cover (§17.3)

File: `python/opendoc_ai/security/sandbox.py`. Used by the worker at
`python/opendoc_ai/workers/worker.py:182`.

### What it does

- Spawns a **fresh child process per job** (`multiprocessing` with `spawn`
  context). Nothing is recycled between jobs, so a poisoned process cannot
  serve the next document.
- Applies a wall-clock timeout (`timeout_s`). On expiry the child is
  hard-killed (`SIGKILL` on POSIX).
- Applies `RLIMIT_AS` (virtual memory cap, Linux only) via `max_memory_mb`.
- Applies `RLIMIT_CPU` (CPU-time cap, Linux only) via `max_cpu_seconds`.
- Optionally redirects `TMPDIR` to a per-job scratch directory.
- Returns `(True, result)` on success, `(False, error_string)` on timeout,
  signal kill, crash, or any exception raised by the callable.
- Also exposes `validate_object_key` to reject absolute paths, `..` segments,
  empty keys, and null bytes in object-store keys.

### What it does NOT cover (yet)

Be explicit about the gaps so operators do not assume protection that is not
there:

- **No seccomp profile.** The child can call any syscall the parent can. The
  Docker-level `security_opt: no-new-privileges:true` in `docker-compose.yml`
  helps but does not replace a seccomp filter on the parser itself.
- **No network egress block inside the process.** Network isolation is a
  deployment concern (container network policy, `iptables`, sidecar proxy).
  `run_with_limits` does not touch sockets.
- **No read-only rootfs enforcement inside the process.** The worker container
  sets `read_only: true` with `tmpfs` on `/tmp` and `/data` in
  `docker-compose.yml`, but a bare-host worker has no such protection.
- **No capability drop.** `cap_drop: ALL` is a compose-level control; the
  Python sandbox does not manipulate capabilities.
- **No cgroup attachment.** Memory/CPU caps are best-effort `RLIMIT` values;
  the OOM killer can still pick a victim. For hard isolation, wrap the parser
  in a short-lived container or systemd scope.
- **No filesystem namespacing.** The child sees the parent's mount table.

In short: `run_with_limits` is the **process + resource** layer. It must be
combined with container-level hardening (`read_only`, `no-new-privileges`,
`mem_limit`, `cpus`, `pids_limit` in `docker-compose.yml`) and network policy
to approach the isolation described in §17.3.

---

## 4. API key usage (§17.4)

File: `python/opendoc_ai/api/auth.py`.

- Set `OPENDOC_API_KEY` in the environment. When unset, the API is open
  (local / self-host mode) — this is intentional for zero-config local runs.
- Every request must carry `X-API-Key: <value>`.
- Workspace is resolved from `X-Workspace` header (default `"default"`),
  **never** from the request body or query string.
- Two integration shapes:
  - FastAPI dependency: `require_api_key` — use on individual routes.
  - ASGI middleware: `ApiKeyMiddleware` — attach once for app-wide enforcement.
- `app.py` wires `ApiKeyMiddleware` when `OPENDOC_API_KEY` is set.

Rotation: change the env var and restart. There is no multi-key store yet;
plan a key table before running multi-tenant in production.

---

## 5. Rate limit and quota enablement (§17.2)

Two modules, two scopes:

### Sliding-window rate limit — `python/opendoc_ai/api/ratelimit.py`

- `OPENDOC_RATE_LIMIT_PER_MINUTE` (default `0` = unlimited). Set to a positive
  integer to enable.
- Keyed by `workspace|api_key`. Denied requests are not recorded.
- Returns HTTP 429 with envelope code `RATE_LIMITED` and a `Retry-After`
  header.
- Install once: `install_rate_limiting(app)` attaches the middleware plus the
  envelope exception handler. `app.py` does this when the module is importable.
- There is also a lower-level helper `check_rate` in
  `python/opendoc_ai/api/quota.py` keyed by workspace only, driven by
  `OPENDOC_RATE_LIMIT_RPM`. Both are available; the middleware in
  `ratelimit.py` is what the control plane uses by default.
- **Single-instance limitation:** the limiter is in-process per worker —
  `SlidingWindowRateLimiter` keeps an in-memory `_buckets` dict, the
  `get_rate_limiter` factory is `@lru_cache`d process-wide, and
  `quota.check_rate` uses a module-level dict. `OPENDOC_RATE_LIMIT_PER_MINUTE`
  / `OPENDOC_RATE_LIMIT_RPM` are therefore enforced **per process**, so the
  effective global limit multiplies by the number of processes/replicas. A
  shared store (e.g. Redis) is required for multi-instance deployments and is
  not implemented today.

### Per-workspace storage quota — `python/opendoc_ai/api/quota.py`

- `OPENDOC_QUOTA_BYTES_PER_WORKSPACE` (default `None` = unlimited). Set to a
  byte count to enable.
- `enforce_quota(session, ws_id, incoming_bytes)` raises `QuotaExceeded` when
  `used + incoming` would exceed the cap.
- The middleware shape in `ratelimit.py` (`StorageQuotaMiddleware`, HTTP 507
  `STORAGE_QUOTA_EXCEEDED`) uses `OPENDOC_STORAGE_QUOTA_BYTES` from the same
  `Settings` object.
- Both modules sum **active** (non-deleted) document bytes plus artifact bytes
  reached through `processing_runs.workspace_id`.

Enable both by setting the env vars; no code change is required.

---

## 6. Secrets — `python/opendoc_ai/security/secrets.py`

- `load_secret(name)` resolves in order:
  1. Env var `OPENDOC_SECRET_<NAME>` (uppercased, dashes to underscores).
  2. File path in `<NAME>_FILE` env var (Docker secrets pattern).
  3. Returns `None` if neither is set.
- `require_secret(name)` — same resolution, raises `SecretMissing` if unset.
  Use this at startup for mandatory credentials (DB password, object-store
  keys) so the process fails fast instead of limping along.
- `redact(text)` masks values of keys matching sensitive patterns
  (`secret`, `token`, `password`, `apikey`, `accesskey`, `authorization`,
  `credential`) with `***REDACTED***`. The sensitive-key predicate lives in
  `observability/logging.py` (`_is_sensitive_key`) — single source of truth.
- `docker-compose.yml` uses `${POSTGRES_PASSWORD:?...}` syntax so compose
  itself refuses to start with an empty password (§17.6 fail-fast).

Do not put secrets in `docker-compose.yml`, `.env` committed to git, or
trace/span attributes. Use a secret manager (Vault, k8s Secret, cloud KMS)
in production.

---

## 7. Encryption at rest — `python/opendoc_ai/security/encrypt.py`

AES-256-GCM with a versioned binary header. The `cryptography` package is an
**optional dependency**: the module always imports, but every operation raises
`UnavailableError` when the library is absent.

### Blob layout (version 1)

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | Magic `b"ODAI"` |
| 4 | 1 | Format version (`0x01`) |
| 5 | 12 | Nonce (AES-GCM standard) |
| 17 | ... | Ciphertext || 16-byte GCM tag |

Magic + version bytes are fed to AES-GCM as associated data, so a future
version bump cannot silently reinterpret an old blob.

### API

- `encrypt_bytes(data, key_b64) -> bytes`
- `decrypt_bytes(blob, key_b64) -> bytes`
- `derive_key(passphrase, salt) -> str` — Scrypt (n=2**14, r=8, p=1),
  returns base64-encoded 32-byte key.
- `HAS_CRYPTOGRAPHY` — boolean flag for callers that want to branch.

Keys are base64-encoded 32-byte values. Set `OPENDOC_ENCRYPTION_KEY` in the
environment; when unset, objects are stored unencrypted. There is no
automatic key rotation yet — plan it before storing long-lived sensitive
documents.

---

## 8. Audit log — `python/opendoc_ai/api/audit.py`

In-memory event log for security-relevant actions: `download`, `export`,
`delete`, `review`. Each event carries timestamp, workspace, event type,
principal, role, resource type/id, outcome, and free-form details.

- `record(...)` — generic event.
- `record_download`, `record_export`, `record_delete`, `record_review` —
  typed helpers.
- `query(workspace=, event_type=, role=, principal=, outcome=)` — filter.
- `clear()` — test isolation.

The log is in-process today. For production, ship events to an external
sink (file, OTLP, database table) — the `record` function is the seam.
`app.py` attaches `AuditMiddleware` when available.

---

## 9. TLS — `python/opendoc_ai/api/tls.py`

`build_ssl_kwargs(settings)` returns `{"ssl_certfile": ..., "ssl_keyfile":
...}` when both `OPENDOC_TLS_CERTFILE` and `OPENDOC_TLS_KEYFILE` are set and
non-empty, or `{}` otherwise. Pass the result to `uvicorn.run` (or
`uvicorn.Config`).

- When neither is set, the API serves plain HTTP — intentional for local
  development and for deployments behind a reverse proxy that terminates TLS.
- There is no automatic cert provisioning (no Let's Encrypt client). Use a
  reverse proxy (Caddy, nginx, Traefik) or an edge TLS terminator in
  production.
- `scripts/gen_dev_certs.py` generates self-signed certs for local testing.
  Do not use them in production.

---

## 10. Compose hardening flags

`docker-compose.yml` applies the following to the `worker` service (§17.3):

```yaml
worker:
  read_only: true          # read-only root filesystem
  tmpfs:
    - /tmp
    - /data                # scratch dirs must be writable
  mem_limit: 1g
  cpus: 1.0
  pids_limit: 256
  security_opt:
    - no-new-privileges:true
```

The `db` (Postgres), `s3` (MinIO), and `rabbitmq` services are behind
compose `profiles:` so they do not start unless explicitly requested. The
Postgres service uses `${POSTGRES_PASSWORD:?...}` to fail fast on empty
credentials.

What is **not** in the compose file today:

- `cap_drop: ALL` with explicit `cap_add` — still on the roadmap.
- Explicit seccomp profile (`--security-opt seccomp=...`).
- `user:` directive to run as non-root inside the container (the Dockerfile
  sets a non-root user, but compose does not pin it).
- Network segmentation between `worker` and the public network.

---

## 11. Still NOT covered

Honest list of gaps. If you are deploying this in a real multi-tenant
environment, plan for these before go-live:

1. **Seccomp profile on the parser process.** `run_with_limits` does not
   restrict syscalls. A malicious PDF that triggers a vulnerable library call
   can still reach the kernel.
2. **Network egress block inside the parser.** The child can open outbound
   sockets. Combine with container network policy or a sidecar deny-all.
3. **Multi-key secret rotation.** `load_secret` reads one value. There is no
   key versioning, no automatic rotation, no secret-expiry check.
4. **Encryption key rotation.** `encrypt.py` writes version 1 blobs. There
   is no re-encryption pipeline and no key registry.
5. **Persistent audit log.** Events live in a process-local list. A crash
   loses them. Ship to disk or an external sink.
6. **Per-API-key scopes.** `auth.py` accepts or rejects a key; it does not
   scope it (`documents:read`, `documents:write`, ...). The Master Plan
   (§17.4) lists the matrix; the code does not enforce it yet.
7. **mTLS between internal services.** Postgres, RabbitMQ, and object
   storage connections are plaintext unless the operator configures TLS at
   the driver level.
8. **Automatic certificate renewal.** No ACME client. Use a reverse proxy.
9. **SBOM and dependency vulnerability scan in CI.** Mentioned in §24.3 of
   the Master Plan; not wired.
10. **Adversarial prompt-injection test suite.** §17.7 calls for it; the
    benchmark harness exists but the adversarial corpus is thin.
11. **`cap_drop: ALL` in compose.** Not yet applied.
12. **Runtime filesystem namespacing inside the sandbox.** The child sees
    the parent's mount table.

Each item is a real control that a production deployment would expect. They
are tracked in the project backlog; contributions welcome.

---

## File index

| Concern | File |
|---|---|
| Sandbox / process isolation | `python/opendoc_ai/security/sandbox.py` |
| Secret loading + redaction | `python/opendoc_ai/security/secrets.py` |
| At-rest encryption | `python/opendoc_ai/security/encrypt.py` |
| API key auth | `python/opendoc_ai/api/auth.py` |
| Rate limit + storage quota (middleware) | `python/opendoc_ai/api/ratelimit.py` |
| Quota helpers (workspace-scoped) | `python/opendoc_ai/api/quota.py` |
| Audit events | `python/opendoc_ai/api/audit.py` |
| TLS helpers | `python/opendoc_ai/api/tls.py` |
| Runtime settings | `python/opendoc_ai/config.py` |
| Worker (uses `run_with_limits`) | `python/opendoc_ai/workers/worker.py` |
| Compose hardening | `docker-compose.yml` |
| Dev cert generator | `scripts/gen_dev_certs.py` |
| Master Plan §17 | `OpenDoc_AI_Master_Plan.md` |
