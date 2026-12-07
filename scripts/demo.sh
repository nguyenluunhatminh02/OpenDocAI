#!/usr/bin/env bash
# demo.sh — 60-second live demo of OpenDoc AI.
#
# Starts uvicorn on port 18770 with a temporary data directory and OCR
# disabled, uploads a sample invoice, polls the processing run until it
# finishes, then exercises classify, index, search, and QA endpoints.
#
# Usage:
#   ./scripts/demo.sh
#
# Environment overrides (all optional):
#   OPENDOC_DEMO_PORT    — port to bind (default 18770)
#   OPENDOC_DEMO_SAMPLE  — path to PDF to upload (default datasets/samples/invoice_001.pdf)
#   OPENDOC_DEMO_KEEP    — set to 1 to skip cleanup (leave server running)
set -euo pipefail

# ---------------------------------------------------------------------------
# Resolve project root (works when invoked from any directory).
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

PORT="${OPENDOC_DEMO_PORT:-18770}"
SAMPLE="${OPENDOC_DEMO_SAMPLE:-datasets/samples/invoice_001.pdf}"
KEEP="${OPENDOC_DEMO_KEEP:-0}"
BASE_URL="http://127.0.0.1:${PORT}"

# ---------------------------------------------------------------------------
# Preflight checks.
# ---------------------------------------------------------------------------
if [[ ! -d ".venv" ]]; then
  echo "ERROR: .venv not found in $PROJECT_ROOT" >&2
  echo "Create it first: python3 -m venv .venv && . .venv/bin/activate && pip install -e ." >&2
  exit 1
fi

if [[ ! -f "$SAMPLE" ]]; then
  echo "ERROR: sample file not found: $SAMPLE" >&2
  exit 1
fi

# shellcheck disable=SC1091
source .venv/bin/activate
export PYTHONPATH="$PROJECT_ROOT/python${PYTHONPATH:+:$PYTHONPATH}"

# ---------------------------------------------------------------------------
# Temporary data directory — isolated from any real data/ state.
# ---------------------------------------------------------------------------
TMP_DATA="$(mktemp -d "${TMPDIR:-/tmp}/opendoc-demo-XXXXXX")"

# ---------------------------------------------------------------------------
# Cleanup trap — always kill the server/worker and remove the temp dir.
# ---------------------------------------------------------------------------
SERVER_PID=""
WORKER_PID=""
_cleanup_process() {
  local pid="$1"
  local name="$2"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    echo ""
    echo "Stopping $name (PID $pid)..."
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
}
cleanup() {
  _cleanup_process "$WORKER_PID" "worker"
  _cleanup_process "$SERVER_PID" "server"
  if [[ "$KEEP" != "1" ]]; then
    rm -rf "$TMP_DATA"
  else
    echo "Temp data kept at: $TMP_DATA"
  fi
}
trap cleanup EXIT INT TERM

# ---------------------------------------------------------------------------
# Start the server in the background.
# ---------------------------------------------------------------------------
echo "=== OpenDoc AI — Live Demo ==="
echo "Port:       $PORT"
echo "Data dir:   $TMP_DATA"
echo "Sample PDF: $SAMPLE"
echo ""

export OPENDOC_DATA_DIR="$TMP_DATA"
export OPENDOC_ENABLE_OCR="false"
export OPENDOC_DATABASE_URL="sqlite:///${TMP_DATA}/opendoc.db"

# Start uvicorn; redirect output to a log so it does not interleave with demo text.
SERVER_LOG="$TMP_DATA/uvicorn.log"
uvicorn opendoc_ai.api.app:app --host 127.0.0.1 --port "$PORT" --log-level warning \
  > "$SERVER_LOG" 2>&1 &
SERVER_PID=$!

# Start the background worker with the same env — without it, uploaded runs
# stay queued forever (the API only enqueues; the worker claims and executes).
WORKER_LOG="$TMP_DATA/worker.log"
python -m opendoc_ai.workers.worker > "$WORKER_LOG" 2>&1 &
WORKER_PID=$!

echo "Server starting (PID $SERVER_PID)..."
echo "Worker starting (PID $WORKER_PID)..."

# ---------------------------------------------------------------------------
# Wait for /healthz.
# ---------------------------------------------------------------------------
MAX_WAIT=30
for i in $(seq 1 $MAX_WAIT); do
  if curl -sf "${BASE_URL}/healthz" > /dev/null 2>&1; then
    echo "Server ready after ${i}s."
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "ERROR: server exited unexpectedly. Log:" >&2
    cat "$SERVER_LOG" >&2
    exit 1
  fi
  if [[ "$i" -eq "$MAX_WAIT" ]]; then
    echo "ERROR: server did not become healthy within ${MAX_WAIT}s." >&2
    cat "$SERVER_LOG" >&2
    exit 1
  fi
  sleep 1
done
echo ""

# ---------------------------------------------------------------------------
# Helper: pretty-print JSON when jq is available, otherwise cat.
# ---------------------------------------------------------------------------
pretty() {
  if command -v jq &>/dev/null; then
    jq .
  else
    cat
  fi
}

# ---------------------------------------------------------------------------
# Use Python/httpx for API calls (curl has issues with FastAPI multipart uploads).
# ---------------------------------------------------------------------------
api_call() {
  local method="$1"
  local url="$2"
  local data="${3:-}"
  local file="${4:-}"

  # Pass values via env vars so JSON quotes in $data never reach Python source.
  OPENDOC_DEMO_HTTP_METHOD="$method" \
  OPENDOC_DEMO_HTTP_URL="$url" \
  OPENDOC_DEMO_HTTP_DATA="$data" \
  OPENDOC_DEMO_HTTP_FILE="$file" \
  python3 << 'PYEOF'
import httpx
import os
import sys

method = os.environ["OPENDOC_DEMO_HTTP_METHOD"]
url = os.environ["OPENDOC_DEMO_HTTP_URL"]
data = os.environ.get("OPENDOC_DEMO_HTTP_DATA", "")
file = os.environ.get("OPENDOC_DEMO_HTTP_FILE", "")

try:
    if method == "GET":
        r = httpx.get(url, timeout=30)
    elif method == "POST":
        if file:
            with open(file, "rb") as f:
                files = {"file": (os.path.basename(file), f, "application/pdf")}
                r = httpx.post(url, files=files, timeout=30)
        elif data:
            r = httpx.post(url, content=data, headers={"Content-Type": "application/json"}, timeout=30)
        else:
            r = httpx.post(url, timeout=30)
    else:
        print(f"Unsupported method: {method}", file=sys.stderr)
        sys.exit(1)

    print(r.text)
except Exception as e:
    print(f"Error: {e}", file=sys.stderr)
    sys.exit(1)
PYEOF
}

# ---------------------------------------------------------------------------
# Step 1: Upload the sample PDF.
# ---------------------------------------------------------------------------
echo "--- Step 1: Upload document ---"
UPLOAD_RESP=$(api_call "POST" "${BASE_URL}/api/v1/documents" "" "$SAMPLE" | pretty)
echo "$UPLOAD_RESP"
echo ""

# Extract run_id and document_id.
if command -v jq &>/dev/null; then
  RUN_ID=$(echo "$UPLOAD_RESP" | jq -r '.processing_run_id')
  DOC_ID=$(echo "$UPLOAD_RESP" | jq -r '.document_id')
else
  RUN_ID=$(echo "$UPLOAD_RESP" | python3 -c "import sys, json; print(json.load(sys.stdin).get('processing_run_id', ''))" 2>/dev/null || echo "")
  DOC_ID=$(echo "$UPLOAD_RESP" | python3 -c "import sys, json; print(json.load(sys.stdin).get('document_id', ''))" 2>/dev/null || echo "")
fi

if [[ -z "$RUN_ID" || "$RUN_ID" == "null" ]]; then
  echo "ERROR: could not extract processing_run_id from upload response." >&2
  exit 1
fi
echo "Run ID:      $RUN_ID"
echo "Document ID: $DOC_ID"
echo ""

# ---------------------------------------------------------------------------
# Step 2: Poll the run until it completes.
# ---------------------------------------------------------------------------
echo "--- Step 2: Poll processing run ---"
MAX_POLL=60
for i in $(seq 1 $MAX_POLL); do
  STATUS_RESP=$(api_call "GET" "${BASE_URL}/api/v1/runs/${RUN_ID}")
  if command -v jq &>/dev/null; then
    STATUS=$(echo "$STATUS_RESP" | jq -r '.status')
  else
    STATUS=$(echo "$STATUS_RESP" | python3 -c "import sys, json; print(json.load(sys.stdin).get('status', ''))" 2>/dev/null || echo "")
  fi
  echo "  [${i}s] status=$STATUS"
  # Terminal run statuses (see quality/checks.py + api/sse.py):
  # succeeded | review_required | failed | cancelled.
  if [[ "$STATUS" == "succeeded" || "$STATUS" == "review_required" \
     || "$STATUS" == "failed" || "$STATUS" == "cancelled" ]]; then
    break
  fi
  if [[ "$i" -eq "$MAX_POLL" ]]; then
    echo "WARNING: run did not complete within ${MAX_POLL}s (status=$STATUS)." >&2
  fi
  sleep 1
done
echo ""

# ---------------------------------------------------------------------------
# Step 3: Fetch the processing result.
# ---------------------------------------------------------------------------
echo "--- Step 3: Processing result (snippet) ---"
RESULT_RESP=$(api_call "GET" "${BASE_URL}/api/v1/runs/${RUN_ID}/result" 2>/dev/null || echo '{}')
if command -v jq &>/dev/null; then
  # Canonical schema (schemas/document.py): meta under .document, elements per
  # page under .pages[].elements, text lives on each element.
  echo "$RESULT_RESP" | jq '{
    source: .document.source_name,
    page_count: .document.page_count,
    element_count: ([.pages[].elements[]] | length),
    text_preview: ([.pages[].elements[].text] | join(" ")[:200])
  }' 2>/dev/null || echo "$RESULT_RESP" | head -c 500
else
  echo "$RESULT_RESP" | head -c 500
fi
echo ""
echo ""

# ---------------------------------------------------------------------------
# Step 4: Classify the document.
# ---------------------------------------------------------------------------
echo "--- Step 4: Classify document ---"
CLASSIFY_RESP=$(api_call "POST" "${BASE_URL}/api/v1/runs/${RUN_ID}/classify" | pretty)
echo "$CLASSIFY_RESP"
echo ""

# ---------------------------------------------------------------------------
# Step 5: Index the document for RAG search.
# ---------------------------------------------------------------------------
echo "--- Step 5: Index document for search ---"
INDEX_RESP=$(api_call "POST" "${BASE_URL}/api/v1/documents/${DOC_ID}/index" | pretty)
echo "$INDEX_RESP"
echo ""

# ---------------------------------------------------------------------------
# Step 6: Search over indexed chunks.
# ---------------------------------------------------------------------------
echo "--- Step 6: Search ---"
SEARCH_RESP=$(api_call "POST" "${BASE_URL}/api/v1/search" '{"query": "invoice total amount", "top_k": 3}' | pretty)
echo "$SEARCH_RESP"
echo ""

# ---------------------------------------------------------------------------
# Step 7: Ask a question (extractive QA).
# ---------------------------------------------------------------------------
echo "--- Step 7: Question answering ---"
QA_RESP=$(api_call "POST" "${BASE_URL}/api/v1/runs/${RUN_ID}/questions" '{"question": "What is the total amount?"}' | pretty)
echo "$QA_RESP"
echo ""

# ---------------------------------------------------------------------------
# Done.
# ---------------------------------------------------------------------------
echo "=== Demo complete ==="
echo "Server was running on ${BASE_URL}"
if [[ "$KEEP" == "1" ]]; then
  echo "Server is still running (PID $SERVER_PID). Press Ctrl-C to stop."
  wait "$SERVER_PID"
fi
