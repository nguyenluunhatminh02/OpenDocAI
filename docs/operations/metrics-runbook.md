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

  # If the worker exposes metrics on a separate port or via a sidecar:
  - job_name: 'opendoc-ai-worker'
    metrics_path: '/metrics'
    scrape_interval: 15s
    static_configs:
      - targets: ['worker:8001']
        labels:
          service: 'opendoc-ai'
          component: 'worker'
```

**Notes:**
- The `/metrics` path is excluded from the `MetricsMiddleware` latency recording
  (so scraping does not inflate its own counters).
- Response content type: `text/plain; version=0.0.4; charset=utf-8`.

---

## 2. Metric Names

### 2.1 API Metrics (`api/metrics.py`)

These are emitted by the `MetricsRegistry` on the API process.

| Metric | Type | Labels | Description |
|---|---|---|---|
| `opendoc_http_requests_total` | counter | `method` | Total HTTP requests by method (GET, POST, etc.) |
| `opendoc_http_request_duration_seconds_count` | summary | `method` | Count of latency observations per method |
| `opendoc_http_request_duration_seconds_sum` | summary | `method` | Sum of latency observations (seconds) per method |
| `opendoc_jobs_succeeded_total` | counter | — | Total worker jobs that succeeded |
| `opendoc_jobs_failed_total` | counter | — | Total worker jobs that failed |
| `opendoc_queue_depth` | gauge | — | Current number of items in the processing queue |

### 2.2 Worker Metrics (`workers/prometheus_export.py`)

These are rendered by `render_worker_metrics()` from a `WorkerMetrics` snapshot.
All names are prefixed with `opendoc_worker_`.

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

---

## 3. Suggested Alerts

### 3.1 Queue Depth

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

```yaml
- alert: OpenDocJobsFailedSpike
  expr: rate(opendoc_jobs_failed_total[5m]) > 0.1
  for: 5m
  labels:
    severity: warning
  annotations:
    summary: "Worker job failure rate is elevated"
    description: "More than 6 jobs failing per minute over the last 5 minutes."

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
more accurate (computed from raw samples).

```yaml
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
curl -s http://localhost:8000/metrics | grep -E "opendoc_worker_jobs_(started|succeeded|failed)_total"
```

If `jobs_started_total` is increasing but `jobs_succeeded_total` is not, workers
are failing. Check logs with `error_code` filter (section 4.2).

### 5.3 Is the queue backing up?

```bash
curl -s http://localhost:8000/metrics | grep opendoc_queue_depth
```

If the value is consistently above 100, scale workers or investigate bottlenecks
(stage latency via `opendoc_worker_stage_*_p95_ms`).

### 5.4 Which stage is slow?

```bash
curl -s http://localhost:8000/metrics | grep -E "opendoc_worker_stage_.*_p95_ms"
```

Compare `extract`, `ocr`, `kie` stages. If `ocr` P95 is high, consider:
- Reducing image resolution before OCR
- Switching OCR engine (EasyOCR vs PaddleOCR)
- Scaling worker count

---

## 6. Integration Checklist

When deploying or upgrading OpenDoc AI, verify:

- [ ] `/metrics` endpoint returns 200 with Prometheus text format
- [ ] Prometheus scrape job is configured and targets are up
- [ ] Alert rules are loaded in Alertmanager
- [ ] Log aggregation (journald, Loki, ELK) is capturing structured JSON
- [ ] `opendoc_queue_depth` gauge is updating (not stuck at 0)
- [ ] `opendoc_worker_jobs_started_total` is incrementing when jobs are submitted
- [ ] No `POISON_MESSAGE` error codes in logs (indicates unrecoverable job failures)

---

## 7. References

- Master Plan §19.2: Prometheus-style `/metrics` endpoint
- Master Plan §19.1: Structured JSON logging
- [`api/metrics.py`](../../python/opendoc_ai/api/metrics.py) — API metrics registry
- [`workers/prometheus_export.py`](../../python/opendoc_ai/workers/prometheus_export.py) — Worker metrics exporter
- [`observability/logging.py`](../../python/opendoc_ai/observability/logging.py) — Structured logging module
