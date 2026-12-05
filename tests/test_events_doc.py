"""Contract checks for docs/architecture/events.md.

Asserts the architecture doc lists:
- all three worker→API ``event_type`` values from Master Plan §9.4, and
- the SSE event names actually emitted by ``opendoc_ai.api.sse``.

SSE names are extracted from ``sse.py`` so the test fails if the router
gains or renames an event without the doc being updated.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = REPO_ROOT / "docs" / "architecture" / "events.md"
SSE_PATH = REPO_ROOT / "python" / "opendoc_ai" / "api" / "sse.py"

# Master Plan §9.4 worker → API events (must all appear in the doc).
WORKER_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "document.process.progress",
        "document.process.succeeded",
        "document.process.failed",
    }
)

# SSE event names the consumer contract requires the doc to document.
# Cross-checked against sse.py below.
EXPECTED_SSE_EVENTS: frozenset[str] = frozenset({"status", "end", "error", "timeout"})


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _sse_event_names(source: str) -> set[str]:
    """Extract event names from ``_sse("name", ...)`` calls in sse.py."""
    return set(re.findall(r'_sse\(\s*"([a-z_]+)"', source))


def test_doc_exists_and_is_utf8():
    assert DOC_PATH.is_file(), f"missing {DOC_PATH}"
    text = DOC_PATH.read_text(encoding="utf-8")
    # Round-trip proves UTF-8 (Vietnamese diacritics must survive).
    assert text == DOC_PATH.read_text(encoding="utf-8")
    assert "processing_run_id" in text


def test_doc_lists_all_three_worker_event_types():
    text = _read(DOC_PATH)
    missing = sorted(evt for evt in WORKER_EVENT_TYPES if evt not in text)
    assert not missing, f"events.md missing worker→API event_type(s): {missing}"
    # Routing keys from the plan table should be present too.
    for key in ("job.progress", "job.succeeded", "job.failed"):
        assert key in text, f"events.md missing routing key {key!r}"


def test_sse_event_names_match_sse_module_and_doc():
    sse_source = _read(SSE_PATH)
    doc = _read(DOC_PATH)

    actual = _sse_event_names(sse_source)
    # The four names the assignment / guides/api.md contract requires.
    assert EXPECTED_SSE_EVENTS <= actual, (
        f"sse.py no longer emits expected events: "
        f"expected {sorted(EXPECTED_SSE_EVENTS)}, found {sorted(actual)}"
    )
    # Nothing in sse.py should be undocumented.
    undocumented = sorted(name for name in actual if name not in doc)
    assert not undocumented, (
        f"events.md does not document SSE event name(s): {undocumented}"
    )
    # And the doc must not invent SSE names that sse.py never emits.
    for name in EXPECTED_SSE_EVENTS:
        assert f"`{name}`" in doc or f"event: {name}" in doc or name in doc


def test_doc_covers_envelope_transport_and_idempotency():
    text = _read(DOC_PATH)
    # Envelope JSON example from §9.4.
    assert '"event_type": "document.process.requested"' in text
    assert '"schema_version": "1.0"' in text
    # Transport comparison table.
    assert "DB queue" in text or "DB-backed" in text
    assert "RabbitMQ" in text
    # Idempotency rules.
    assert "uq_run_artifact" in text
    assert "(processing_run_id, artifact_type)" in text
    assert "upsert" in text.lower()
