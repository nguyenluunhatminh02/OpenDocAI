# Metrics Runbook

Operational reference for Prometheus metrics, alerting rules, and log inspection
for OpenDoc AI. Covers the API (`/metrics` endpoint) and the background worker
(in-process metrics rendered to Prometheus text format).

**Scope:** metric names, scrape configuration, suggested alerts, and log checks.

**Related:**
- [`runbook-backup.md`](runbook-backup.md) — backup procedures
- [`runbook-restore.md`](runbook-restore.md) — restore procedures
- [`rpo-rto.md`](rpo-rto.md) — RPO/RTO targets
- Source: `python/opendoc_ai/api/metrics.py`, `python/opendoc_ai/workers/prometheus_export.py`
- Logging: `python/opendoc_ai/observability/logging.py`

---

## 1. Prometheus Scrape Configuration

The API exposes `/metrics` on the same port as the REST API (default `8000`).
Add this to your `prometheus.yml`:

```yaml
scrape_configs:
  - job_name: 'opendoc-ai-api'
    metrics_path: '/metrics'
    scrape_interval: 15s
    static_configs:
      - targets: ['api:8000']
        labels:
          service: 'opendoc-ai'
          component: 'api'
```

**Worker metrics are NOT scrapeable.** The worker does not expose any HTTP
endpoint. `render_worker_metrics()` (workers/prometheus_export.py) only renders
a `WorkerMetrics` snapshot to Prometheus text **in-process** — there is no
`worker:8001` (or any other) port to scrape. Do **not** add a scrape job for
the worker; doing so would fail. See §2.3 (Known Exposure Gaps).

**Notes:**
- The `/metrics` path is excluded from the `MetricsMiddleware` latency recording
  (so scraping does not inflate its own counters).
- Response content type: `text/plain; version=0.0.4; charset=utf-8`.
- Only `opendoc_http_*`, `opendoc_jobs_*`, and `opendoc_queue_depth` are served
  by the API `/metrics` endpoint. `opendoc_worker_*` names never appear there.

---

## 2. Metric Names

### 2.1 API Metrics (`api/metrics.py`)

These are emitted by the `MetricsRegistry` on the API process and served by
`GET /metrics`. This is the **only** metrics surface OpenDoc AI exposes over
HTTP.

| Metric | Type | Labels | Description |
|---|---|---|---|
| `opendoc_http_requests_total` | counter | `method` | Total HTTP requests by method (GET, POST, etc.) |
| `opendoc_http_request_duration_seconds_count` | summary | `method` | Count of latency observations per method |
| `opendoc_http_request_duration_seconds_sum` | summary | `method` | Sum of latency observations (seconds) per method |
| `opendoc_jobs_succeeded_total` | counter | — | Total worker jobs that succeeded (updated in-process by `workers/worker.py`) |
| `opendoc_jobs_failed_total` | counter | — | Total worker jobs that failed (updated in-process by `workers/worker.py`) |
| `opendoc_queue_depth` | gauge | — | Current number of items in the processing queue (**not updated in production — see §2.3**) |

### 2.2 Worker Metrics (`workers/prometheus_export.py`)

**Exposure status: in-process only — NOT served over HTTP.** These are rendered
by `render_worker_metrics()` from a `WorkerMetrics` snapshot into a string;
no route or exporter ever serves that string. They cannot be scraped from
`:8000` or any other port (see §1 and §2.3). All names are prefixed with
`opendoc_worker_`.

| Metric | Type | Labels | Description |
|---|---|---|---|
| `opendoc_worker_jobs_started_total` | counter | — | Total jobs started |
| `opendoc_worker_jobs_succeeded_total` | counter | — | Total jobs succeeded |
| `opendoc_worker_jobs_failed_total` | counter | — | Total jobs failed |
| `opendoc_worker_pages_processed_total` | counter | — | Total pages processed across all jobs |
| `opendoc_worker_duration_count` | gauge | — | Number of overall duration samples |
| `opendoc_worker_duration_total_ms` | gauge | — | Total overall duration (ms) |
| `opendoc_worker_duration_mean_ms` | gauge | — | Mean overall duration (ms) |
| `opendoc_worker_duration_min_ms` | gauge | — | Min overall duration (ms) |
| `opendoc_worker_duration_max_ms` | gauge | — | Max overall duration (ms) |
| `opendoc_worker_duration_p50_ms` | gauge | — | P50 overall duration (ms) |
| `opendoc_worker_duration_p95_ms` | gauge | — | P95 overall duration (ms) |
| `opendoc_worker_stage_{stage}_count` | gauge | `stage` | Count of duration samples per stage (e.g. `extract`, `ocr`) |
| `opendoc_worker_stage_{stage}_total_ms` | gauge | `stage` | Total duration (ms) per stage |
| `opendoc_worker_stage_{stage}_mean_ms` | gauge | `stage` | Mean duration (ms) per stage |
| `opendoc_worker_stage_{stage}_min_ms` | gauge | `stage` | Min duration (ms) per stage |
| `opendoc_worker_stage_{stage}_max_ms` | gauge | `stage` | Max duration (ms) per stage |
| `opendoc_worker_stage_{stage}_p50_ms` | gauge | `stage` | P50 duration (ms) per stage |
| `opendoc_worker_stage_{stage}_p95_ms` | gauge | `stage` | P95 duration (ms) per stage |
| `opendoc_worker_queue_depth` | gauge | — | Current queue depth (when passed to renderer) |

### 2.3 Known Exposure Gaps

1. **Worker metrics are not scrapeable.** `render_worker_metrics()` output is
   never served over HTTP; there is no `worker:8001` endpoint. All
   `opendoc_worker_*` names in §2.2 exist only as in-process render output.
   Alerting on them (e.g. `OpenDocWorkerJobsFailedSpike`, §3.2) will not work
   until a worker `/metrics` endpoint (or sidecar) is built.
2. **`opendoc_jobs_*` visibility is process-local.** `workers/worker.py` now
   calls `record_job_succeeded()` / `record_job_failed()` on the shared
   `MetricsRegistry`, so `opendoc_jobs_succeeded_total` /
   `opendoc_jobs_failed_total` increment for jobs processed **in that same
   process**. When the worker runs as a separate process from the API (the
   compose default), its registry is not the one served by `GET /metrics` —
   API-side counters then stay at 0. The RabbitMQ consumer path
   (`workers/queue_consumer.py`) does not update these counters yet either.
3. **`opendoc_queue_depth` is never updated in production.**
   `set_queue_depth()` is only called from tests; the gauge is always `0` on a
   live `/metrics` scrape. Queue depth should be derived from logs/DB until an
   updater is wired.

---

## 3. Suggested Alerts

### 3.1 Queue Depth

**Caveat:** the `opendoc_queue_depth` gauge is never updated in production
(see §2.3), so these alerts will never fire on a live scrape today. Keep them
for when an updater is wired; until then, derive queue depth from the
`ProcessingRun` table (`status = 'queued'`) or worker logs.

```yaml
- alert: OpenDocQueueDepthHigh
  expr: opendoc_queue_depth > 100
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Queue depth is above 100 for 5 minutes"
    description: "Current queue depth: {{ $value }}. Workers may be saturated or stalled."

- alert: OpenDocQueueDepthCritical
  expr: opendoc_queue_depth > 500
  for: 2m
  labels:
    severity: critical
  annotations:
    summary: "Queue depth is above 500 for 2 minutes"
    description: "Current queue depth: {{ $value }}. Immediate investigation required."
```

### 3.2 Jobs Failed Spike

`opendoc_jobs_failed_total` is scraped from the API `/metrics` endpoint and is
updated in-process by `workers/worker.py` (see §2.3 for the process-local
visibility caveat). The `opendoc_worker_*` alert below is documented for
completeness but is **not currently scrapeable** (worker metrics are
in-process only).

```yaml
- alert: OpenDocJobsFailedSpike
  expr: rate(opendoc_jobs_failed_total[5m]) > 0.1
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Worker job failure rate is elevated"
    description: "More than 6 jobs failing per minute over the last 5 minutes."

# NOT FIRES TODAY: opendoc_worker_jobs_failed_total is not exposed over HTTP
# (see §2.3). Kept as a template for when a worker /metrics endpoint exists.
- alert: OpenDocWorkerJobsFailedSpike
  expr: rate(opendoc_worker_jobs_failed_total[5m]) > 0.1
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Worker process job failure rate is elevated"
    description: "Worker-side failure rate exceeds threshold."
```

### 3.3 HTTP Latency P95

```yaml
- alert: OpenDocHttpLatencyP95High
  expr: |
    histogram_quantile(0.95,
      rate(opendoc_http_request_duration_seconds_bucket[5m])
    ) > 5.0
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "HTTP P95 latency exceeds 5 seconds"
    description: "P95 latency is {{ $value }}s over the last 5 minutes."
```

**Note:** The API metrics module emits a summary (count + sum), not a histogram
with buckets. For true P95 from summary data, use:

```promql
# Approximate P95 from summary (requires _count and _sum):
opendoc_http_request_duration_seconds_sum /
opendoc_http_request_duration_seconds_count > 2.0
```

For precise P95, the worker-side `opendoc_worker_duration_p95_ms` metric is
more accurate (computed from raw samples) — but it is **not scrapeable today**
(see §2.3), so use the summary average above or structured logs (§4) instead.

```yaml
# NOT FIRES TODAY: opendoc_worker_duration_p95_ms is not exposed over HTTP
# (see §2.3). Kept as a template for when a worker /metrics endpoint exists.
- alert: OpenDocWorkerDurationP95High
  expr: opendoc_worker_duration_p95_ms > 10000
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Worker P95 job duration exceeds 10 seconds"
    description: "P95 duration is {{ $value }}ms."
```

---

## 4. Log Checks

OpenDoc AI uses structured JSON logging (`observability/logging.py`). Every log
line is a single JSON object with standard fields.

### 4.1 Standard Log Fields

| Field | Description |
|---|---|
| `timestamp` | ISO-8601 UTC timestamp |
| `level` | Log level (INFO, WARNING, ERROR, CRITICAL) |
| `service` | Service name (default: `opendoc-ai`, override via `OPENDOC_SERVICE_NAME`) |
| `request_id` | Per-request identifier (API) |
| `processing_run_id` | Worker run identifier |
| `document_id` | Document being processed |
| `stage` | Processing stage (e.g. `extract`, `ocr`, `kie`) |
| `engine` | Engine used (e.g. `easyocr`, `pymupdf`) |
| `duration_ms` | Duration of the operation in milliseconds |
| `error_code` | Error code if the operation failed |

### 4.2 Useful Log Queries

**Find all errors in the last hour:**
```bash
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.level == "ERROR")'
```

**Find failed jobs with error codes:**
```bash
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.error_code != null) | {processing_run_id, document_id, error_code, stage}'
```

**Track a specific document through the pipeline:**
```bash
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.document_id == "doc_abc123")'
```

**Find slow operations (duration > 5s):**
```bash
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.duration_ms > 5000) | {event, duration_ms, stage, document_id}'
```

**Check for poison messages (repeated failures):**
```bash
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.error_code == "POISON_MESSAGE")'
```

### 4.3 Security: Redaction

The logging module automatically redacts:
- **Sensitive keys:** any key containing `secret`, `token`, `password`, `apikey`,
  `accesskey`, `authorization`, or `credential` (case-insensitive).
- **Content keys:** `text`, `content`, `raw`, `body`, `html`, `markdown`, etc.
  (document content is never logged).

Redacted values appear as `"***REDACTED***"` in log output.

---

## 5. Quick Diagnostics

### 5.1 Is the metrics endpoint responding?

```bash
curl -s http://localhost:8000/metrics | head -20
```

Expected: Prometheus text format with `# HELP` and `# TYPE` lines.

### 5.2 Are workers processing jobs?

```bash
curl -s http://localhost:8000/metrics | grep -E "opendoc_jobs_(succeeded|failed)_total"
```

`opendoc_jobs_*` only increments when jobs are processed in the same process
that serves `/metrics` (see §2.3). With a separately deployed worker these
counters stay at `0` — that is expected, not a failure. The `opendoc_worker_*`
names do **not** appear on `:8000` at all. Prefer log-based checks (§4.2) to
confirm worker activity.

### 5.3 Is the queue backing up?

```bash
curl -s http://localhost:8000/metrics | grep opendoc_queue_depth
```

**Note:** this gauge is not updated in production (always `0`, see §2.3).
Query the database instead:

```bash
# Count of runs waiting to be claimed
# (SQL) SELECT COUNT(*) FROM processing_runs WHERE status = 'queued';
```

If the value is consistently above 100, scale workers or investigate
bottlenecks (stage latency via logs — §4.2).

### 5.4 Which stage is slow?

Worker stage metrics (`opendoc_worker_stage_{stage}_p95_ms`) are in-process
only and cannot be scraped (see §1/§2.3). Use structured logs instead:

```bash
# Per-stage durations from the structured log stream
journalctl -u opendoc-ai --since "15 minutes ago" | jq 'select(.duration_ms != null) | {stage, duration_ms, document_id}'
```

Compare `extract`, `ocr`, `kie` stages. If `ocr` P95 is high, consider:
- Reducing image resolution before OCR
- Switching OCR engine (EasyOCR vs PaddleOCR)
- Scaling worker count

---

## 6. Integration Checklist

When deploying or upgrading OpenDoc AI, verify:

- [ ] `/metrics` endpoint returns 200 with Prometheus text format
- [ ] Prometheus scrape job is configured and targets are up (API only — the
      worker has no scrapeable endpoint, §1/§2.3)
- [ ] Alert rules are loaded in Alertmanager
- [ ] Log aggregation (journald, Loki, ELK) is capturing structured JSON
- [ ] Worker activity confirmed via logs (§4.2) — `opendoc_worker_*` metrics
      are in-process only and `opendoc_queue_depth` is not updated in
      production (§2.3)
- [ ] No `POISON_MESSAGE` error codes in logs (indicates unrecoverable job failures)

---

## 7. LLM and RAG Observability

### 7.1 Current State

**LLM extraction** (`extraction/llm_gate.py`, `extraction/llm_client.py`) and **RAG search** (`rag/store.py`, `rag/chunk.py`) currently emit **structured logging events only** — no Prometheus metrics are collected for these subsystems.

This is a known gap. The sections below document what IS emitted via logs and suggest alerting strategies based on log patterns.

### 7.2 Structured Log Events

#### 7.2.1 LLM Extraction Events

The LLM gate emits warning-level logs on failures:

| Event Pattern | Level | Fields | Description |
|---|---|---|---|
| `"LLM extraction failed: ..."` | WARNING | `error_code="LLM_UNAVAILABLE"` | LLM request failed (timeout, HTTP error, parse error) |
| `"LLM extraction unexpected error: ..."` | WARNING | `error_code="LLM_UNAVAILABLE"` | Unexpected exception during LLM extraction |

**Log query examples:**

```bash
# Find all LLM failures in the last hour
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.message | contains("LLM extraction failed"))'

# Count LLM_UNAVAILABLE errors by document
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.error_code == "LLM_UNAVAILABLE") | {document_id, processing_run_id}'

# Track LLM success/failure rate via merged results
journalctl -u opendoc-ai --since "1 hour ago" | jq 'select(.llm.status != null) | {document_id, status: .llm.status, fields: .llm.fields_extracted}'
```

**Note:** The LLM gate never logs document content or API keys. Error messages are sanitized and truncated to 200 characters.

#### 7.2.2 RAG Search Events

RAG operations (`rag/store.py`) do not emit structured logs. Search performance and hit rates are **not currently observable** via logs or metrics.

#### 7.2.3 Document Classification Events

Classification (`classify/document_class.py`) runs offline rules and does not emit logs. The optional LLM classification path (`classify_with_llm`) is a stub that raises `NotImplementedError` and is never invoked by the default pipeline.

### 7.3 Suggested Alerts (Log-Based)

Since LLM/RAG lack Prometheus metrics, alerting must be based on log aggregation (e.g., Loki, ELK, or simple grep-based monitoring).

#### 7.3.1 LLM Unavailability Spike

```yaml
# Loki/LogQL example (adapt to your log aggregation system):
- alert: OpenDocLlmUnavailableSpike
  expr: |
    sum(rate({service="opendoc-ai"} |= "LLM_UNAVAILABLE" [5m])) > 0.1
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "LLM extraction failure rate is elevated"
    description: "More than 6 LLM failures per minute over the last 5 minutes. Check LLM provider status, API key validity, and network connectivity."
```

**Manual check:**
```bash
# Count LLM failures in the last 5 minutes
journalctl -u opendoc-ai --since "5 minutes ago" | grep -c "LLM_UNAVAILABLE"
```

#### 7.3.2 LLM Latency (Inferred from Job Duration)

LLM extraction runs inside the worker pipeline. Elevated worker job duration
may indicate LLM latency issues when LLM is enabled — measure it from
structured logs (`duration_ms` on pipeline/job events), since
`opendoc_worker_duration_p95_ms` is in-process only and not scrapeable (§2.3).

```yaml
# NOT FIRES TODAY: opendoc_worker_duration_p95_ms is not exposed over HTTP
# (see §2.3). Kept as a template for when a worker /metrics endpoint exists.
- alert: OpenDocWorkerDurationP95HighWithLlm
  expr: |
    opendoc_worker_duration_p95_ms > 30000
    and on() count({service="opendoc-ai"} |= "llm.status=success") > 0
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Worker P95 duration is high and LLM is active"
    description: "P95 duration is {{ $value }}ms. LLM extraction may be contributing to latency. Check LLM provider latency and timeout settings."
```

### 7.4 Known Gaps

The following observability gaps are known and should be addressed in future iterations:

1. **No LLM request metrics:**
   - Missing: `opendoc_llm_requests_total{status}` (counter for success/failure/timeout)
   - Missing: `opendoc_llm_request_duration_seconds` (histogram for LLM API latency)
   - Missing: `opendoc_llm_tokens_used_total{type}` (counter for prompt/completion tokens)

2. **No RAG search metrics:**
   - Missing: `opendoc_rag_searches_total{workspace_id}` (counter for search requests)
   - Missing: `opendoc_rag_search_duration_seconds` (histogram for search latency)
   - Missing: `opendoc_rag_hits_returned` (histogram for result count per search)
   - Missing: `opendoc_rag_chunks_indexed_total{workspace_id}` (counter for chunk indexing)

3. **No classification metrics:**
   - Missing: `opendoc_classifications_total{doc_type,method}` (counter for classification events)
   - Missing: `opendoc_classification_confidence` (histogram for confidence scores)

4. **No LLM cost tracking:**
   - Missing: token usage metrics for cost estimation
   - Missing: per-workspace or per-document LLM usage aggregation

### 7.5 Feature Flags and Defaults

- **LLM extraction** is disabled by default. Enable via `OPENDOC_LLM_PROVIDER` environment variable. When unset, `maybe_llm_extract()` returns `None` and no LLM requests are made.
- **RAG search** is always available (no feature flag). Workspace isolation is enforced at the database query level.
- **LLM classification** is a stub and never invoked by the default pipeline.

### 7.6 Security: What is NOT Logged

The LLM modules enforce strict redaction:
- API keys are never logged (redacted in error messages)
- Document content is never logged (only metadata like `document_id`, `processing_run_id`)
- Authorization headers are redacted
- Response bodies are truncated to 200 characters

See `extraction/llm_client.py` for the `_redact()` and `_sanitize_body()` implementations.

---

## 8. References

- Master Plan §19.2: Prometheus-style `/metrics` endpoint
- Master Plan §19.1: Structured JSON logging
- [`api/metrics.py`](../../python/opendoc_ai/api/metrics.py) — API metrics registry
- [`workers/prometheus_export.py`](../../python/opendoc_ai/workers/prometheus_export.py) — Worker metrics exporter
- [`observability/logging.py`](../../python/opendoc_ai/observability/logging.py) — Structured logging module
- [`extraction/llm_gate.py`](../../python/opendoc_ai/extraction/llm_gate.py) — LLM extraction gate
- [`extraction/llm_client.py`](../../python/opendoc_ai/extraction/llm_client.py) — LLM HTTP client
- [`rag/store.py`](../../python/opendoc_ai/rag/store.py) — RAG chunk storage and search
- [`classify/document_class.py`](../../python/opendoc_ai/classify/document_class.py) — Document classification
