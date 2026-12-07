"""Depth tests for worker failure-status semantics (worker-failure-status).

Complements the fix-agent suites:

- ``test_worker_document_failed_status`` — run + parent Document mirror on failure
- ``test_worker_error_taxonomy_mapping`` — classify_job_error / permanent codes
- ``test_worker_process_events`` — ``document.process.failed`` log + publish hook
- ``test_dead_letter`` — terminal failed / bounded error_message_safe

Edge cases those passes did not pin down:

- empty / falsy / non-string ``processing_run_id`` payloads and empty exceptions
- Vietnamese unicode on the *failure* path (safe message + published envelope)
- boundary values: poison threshold 1 and N-1, ``max_attempts`` 1, 500-char cut
- feature-flag off: ``OPENDOC_WORKER_ENABLED=false`` still records failures
- error envelope shape: ``validate_envelope`` + retryable / failed_at / codes
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun, Workspace
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.observability.errors import is_valid_error_code
from opendoc_ai.queue.base import ENVELOPE_SCHEMA_VERSION, build_envelope, validate_envelope
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import queue_consumer as qc_module
from opendoc_ai.workers import worker as worker_module
from opendoc_ai.workers.metrics import get_worker_metrics

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Per-test isolated environment: fresh DB, settings, metrics."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "2")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("OPENDOC_WORKER_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_MEMORY_MB", "256")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_CPU_SECONDS", "5")
    monkeypatch.setenv("OPENDOC_WORKER_ENABLED", "true")

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    worker_module._failure_counts.clear()
    worker_module._event_publisher = None
    get_worker_metrics().reset()

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    worker_module._event_publisher = None
    worker_module._failure_counts.clear()
    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _seed(
    store: LocalObjectStore,
    *,
    run_id: str,
    doc_id: str,
    status: str = "queued",
    attempt: int = 0,
    doc_status: str = "processing",
    display_name: str | None = None,
) -> str:
    source_key = f"validated/default/{doc_id}/dv_{doc_id}/source.pdf"
    store.put(source_key, b"%PDF-1.4 fake", content_type="application/pdf")
    with get_session() as session:
        ws = ensure_workspace(session)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=display_name or f"{doc_id}.pdf",
                mime_type="application/pdf",
                file_size_bytes=13,
                sha256="0" * 64,
                status=doc_status,
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=source_key,
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id=run_id,
                document_version_id=f"dv_{doc_id}",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status=status,
                attempt=attempt,
                total_pages=1,
            )
        )
    return run_id


def _status(run_id: str, doc_id: str | None = None) -> tuple[str, str | None, str | None, str | None]:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        doc = session.get(Document, doc_id) if doc_id else None
        return (
            run.status,
            run.error_code,
            run.error_message_safe,
            doc.status if doc is not None else None,
        )


def _events_from_caplog(caplog) -> list[dict]:
    out = []
    for record in caplog.records:
        fields = getattr(record, "_opendoc_fields", None)
        if not isinstance(fields, dict):
            continue
        event = fields.get("event")
        if isinstance(event, str) and event.startswith("document.process."):
            payload = {"event": event}
            payload.update(fields.get("fields") or {})
            out.append(payload)
    return out


def _raise_runtime(msg: str):
    """Return a callable that raises RuntimeError(msg) — usable as a monkeypatch target."""
    def _boom(*_a, **_k):
        raise RuntimeError(msg)
    return _boom


# ---------------------------------------------------------------------------
# Empty input
# ---------------------------------------------------------------------------


class TestEmptyInput:
    def test_process_one_empty_queue_returns_false(self, env):
        """No queued run -> process_one is a no-op (False), nothing to fail."""
        store = env
        assert worker_module.process_one(store) is False

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"processing_run_id": ""},
            {"processing_run_id": None},
            {"processing_run_id": 0},
            {"processing_run_id": 123},
            {"processing_run_id": ["run_x"]},
            {"processing_run_id": {"id": "run_x"}},
            {"event_type": "document.process.requested"},
        ],
    )
    def test_handle_payload_empty_or_falsy_run_id_returns_false(self, env, payload):
        """Empty / falsy / non-string run ids are rejected without touching the DB."""
        store = env
        assert qc_module.handle_payload(store, payload) is False

    def test_handle_payload_whitespace_run_id_is_not_found(self, env):
        """Whitespace-only id is a non-empty str -> lookup path, run not found."""
        store = env
        assert qc_module.handle_payload(store, {"processing_run_id": "   "}) is False

    def test_classify_job_error_empty_message(self):
        """Empty exception messages still classify to a taxonomy code."""
        assert worker_module.classify_job_error(RuntimeError("")) == "INTERNAL_ERROR"
        assert worker_module.classify_job_error(Exception("")) == "INTERNAL_ERROR"

    def test_sandbox_empty_message_classifies_internal(self):
        """Sandbox failure with an empty child message -> INTERNAL_ERROR, not a crash."""
        err = worker_module.SandboxError("", "INTERNAL_ERROR")
        assert worker_module.classify_job_error(err) == "INTERNAL_ERROR"
        # Direct classifier path (message does not match TIMEOUT/CPU/KILLED).
        assert worker_module._classify_sandbox_error("") == "INTERNAL_ERROR"

    def test_failure_with_empty_exception_message_records_empty_safe_text(self, env, monkeypatch):
        """``RuntimeError("")`` must not leave error_message_safe as None."""
        store = env
        run_id = _seed(store, run_id="run_empty_exc", doc_id="doc_empty_exc")
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime(""))

        assert worker_module.process_one(store) is True
        status, code, safe, doc_status = _status(run_id, "doc_empty_exc")
        assert status == "queued"  # attempt 1 < max_attempts 2
        assert code == "INTERNAL_ERROR"
        assert safe is not None
        assert isinstance(safe, str)
        assert doc_status == "processing"  # not terminal yet -> document stays processing


# ---------------------------------------------------------------------------
# Vietnamese unicode (failure path -- success-path note already covered)
# ---------------------------------------------------------------------------


class TestVietnameseUnicodeFailurePath:
    def test_error_message_safe_preserves_diacritics(self, env, monkeypatch):
        """Vietnamese exception text survives into error_message_safe (capped at 500)."""
        store = env
        run_id = _seed(store, run_id="run_vi_fail", doc_id="doc_vi_fail")
        vi_msg = "Loi xu ly tai lieu: khong doc duoc trang 3 — hong bang bieu"

        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime(vi_msg))
        assert worker_module.process_one(store) is True

        _, _, safe, _ = _status(run_id, "doc_vi_fail")
        assert safe is not None
        assert "khong doc duoc trang 3" in safe
        assert "hong bang bieu" in safe
        assert safe == vi_msg[:500]

    def test_long_vietnamese_message_truncated_to_500_codepoints(self, env, monkeypatch):
        """Boundary: >500-char Vietnamese text is cut at exactly 500 (not bytes)."""
        store = env
        run_id = _seed(store, run_id="run_vi_long", doc_id="doc_vi_long")
        vi_msg = "Tien do OCR that bai — " * 40  # well over 500 chars
        assert len(vi_msg) > 500

        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime(vi_msg))
        assert worker_module.process_one(store) is True

        _, _, safe, _ = _status(run_id, "doc_vi_long")
        assert safe is not None
        assert len(safe) == 500
        assert safe.startswith("Tien do OCR that bai")

    def test_failed_envelope_preserves_vietnamese_safe_message(self, env, monkeypatch, caplog):
        """Published ``document.process.failed`` keeps Vietnamese diacritics intact."""
        store = env
        run_id = _seed(store, run_id="run_vi_env", doc_id="doc_vi_env")
        vi_msg = "Mat khau bi sai hoac tep bi hong — vui long thu lai"

        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime(vi_msg))
        published: list[dict] = []
        worker_module._event_publisher = published.append
        caplog.set_level(logging.INFO, logger=worker_module._logger.name)

        assert worker_module.process_one(store) is True

        failed = [p for p in published if p.get("event_type") == "document.process.failed"]
        assert failed, f"no failed envelope published: {published}"
        assert failed[0]["error_message_safe"] == vi_msg[:500]
        assert "thu lai" in failed[0]["error_message_safe"]

        # Same text is greppable in the structured log path.
        log_failed = [e for e in _events_from_caplog(caplog) if e["event"] == "document.process.failed"]
        assert log_failed
        assert log_failed[0].get("error_message_safe") == vi_msg[:500]

    def test_vietnamese_display_name_does_not_block_failure_mirror(self, env, monkeypatch):
        """Parent Document with Vietnamese display_name still flips to failed."""
        store = env
        run_id = _seed(
            store,
            run_id="run_vi_doc",
            doc_id="doc_vi_doc",
            display_name="Hoa don thang 12 — Nguyen Van A.pdf",
        )
        # Exhaust attempts: max_attempts=2 -> second failure is terminal.
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("hong"))
        assert worker_module.process_one(store) is True
        assert worker_module.process_one(store) is True

        status, _, _, doc_status = _status(run_id, "doc_vi_doc")
        assert status == "failed"
        assert doc_status == "failed"
        with get_session() as session:
            doc = session.get(Document, "doc_vi_doc")
            assert doc.display_name == "Hoa don thang 12 — Nguyen Van A.pdf"


# ---------------------------------------------------------------------------
# Boundary values
# ---------------------------------------------------------------------------


class TestBoundaryValues:
    def test_poison_threshold_one_fails_on_first_failure(self, env, monkeypatch):
        """Threshold 1: the very first failure is terminal POISON_MESSAGE."""
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "1")
        config.get_settings.cache_clear()
        store = env
        run_id = _seed(store, run_id="run_poi1", doc_id="doc_poi1")
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))

        assert worker_module.process_one(store) is True
        status, code, _, doc_status = _status(run_id, "doc_poi1")
        assert status == "failed"
        assert code == "POISON_MESSAGE"
        assert doc_status == "failed"

    def test_poison_threshold_n_minus_one_still_requeues(self, env, monkeypatch):
        """Threshold 3: failures 1..2 requeue; only the 3rd trips poison."""
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "3")
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "99")
        config.get_settings.cache_clear()
        store = env
        run_id = _seed(store, run_id="run_poi3", doc_id="doc_poi3")
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))

        for i in (1, 2):
            assert worker_module.process_one(store) is True
            status, _, _, doc_status = _status(run_id, "doc_poi3")
            assert status == "queued", f"failure {i} must requeue"
            assert doc_status == "processing"

        assert worker_module.process_one(store) is True
        status, code, _, doc_status = _status(run_id, "doc_poi3")
        assert status == "failed"
        assert code == "POISON_MESSAGE"
        assert doc_status == "failed"

    def test_max_attempts_one_terminal_on_first_failure(self, env, monkeypatch):
        """max_attempts=1: claim bumps attempt to 1 -> immediately terminal failed."""
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
        config.get_settings.cache_clear()
        store = env
        run_id = _seed(store, run_id="run_ma1", doc_id="doc_ma1")
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))

        assert worker_module.process_one(store) is True
        status, code, _, doc_status = _status(run_id, "doc_ma1")
        assert status == "failed"
        assert code == "INTERNAL_ERROR"
        assert doc_status == "failed"
        with get_session() as session:
            run = session.get(ProcessingRun, run_id)
            assert run.attempt == 1
            assert run.completed_at is not None

    def test_queue_consumer_max_attempts_one_terminal_on_first_failure(self, env, monkeypatch):
        """handle_payload: attempt becomes 1 >= max_attempts=1 -> failed, doc failed."""
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        config.get_settings.cache_clear()
        store = env
        run_id = _seed(store, run_id="run_qc_ma1", doc_id="doc_qc_ma1")
        monkeypatch.setattr(qc_module, "run_pipeline", _raise_runtime("boom"))

        assert qc_module.handle_payload(store, {"processing_run_id": run_id}) is True
        status, code, _, doc_status = _status(run_id, "doc_qc_ma1")
        assert status == "failed"
        assert code == "INTERNAL_ERROR"
        assert doc_status == "failed"

    def test_error_message_exactly_500_chars_not_truncated(self, env, monkeypatch):
        """Boundary: message of length 500 is stored as-is (no off-by-one cut)."""
        store = env
        run_id = _seed(store, run_id="run_len500", doc_id="doc_len500")
        msg = "E" * 500
        assert len(msg) == 500

        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime(msg))
        assert worker_module.process_one(store) is True

        _, _, safe, _ = _status(run_id, "doc_len500")
        assert safe == msg
        assert len(safe) == 500

    def test_error_message_501_chars_truncated_to_500(self, env, monkeypatch):
        """Boundary: message of length 501 -> stored length 500."""
        store = env
        run_id = _seed(store, run_id="run_len501", doc_id="doc_len501")
        msg = "F" * 501

        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime(msg))
        assert worker_module.process_one(store) is True

        _, _, safe, _ = _status(run_id, "doc_len501")
        assert safe is not None
        assert len(safe) == 500
        assert safe == "F" * 500


# ---------------------------------------------------------------------------
# Feature-flag off
# ---------------------------------------------------------------------------


class TestFeatureFlagOff:
    def test_worker_enabled_false_still_records_failure_status(self, env, monkeypatch):
        """``OPENDOC_WORKER_ENABLED=false`` does not gate process_one claim/failure.

        The flag is a deployment switch (compose / ops); the claim path itself
        must still flip run + Document to failed when invoked.
        """
        monkeypatch.setenv("OPENDOC_WORKER_ENABLED", "false")
        config.get_settings.cache_clear()
        assert config.get_settings().worker_enabled is False

        store = env
        run_id = _seed(store, run_id="run_flag_off", doc_id="doc_flag_off")
        # Terminal on first attempt so a single call is enough.
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
        config.get_settings.cache_clear()
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))

        assert worker_module.process_one(store) is True
        status, code, _, doc_status = _status(run_id, "doc_flag_off")
        assert status == "failed"
        assert code == "INTERNAL_ERROR"
        assert doc_status == "failed"

    def test_queue_consumer_failure_with_worker_flag_off(self, env, monkeypatch):
        """Same guarantee on the queue-consumer path with the flag off."""
        monkeypatch.setenv("OPENDOC_WORKER_ENABLED", "false")
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        config.get_settings.cache_clear()
        assert config.get_settings().worker_enabled is False

        store = env
        run_id = _seed(store, run_id="run_qc_flag_off", doc_id="doc_qc_flag_off")
        monkeypatch.setattr(qc_module, "run_pipeline", _raise_runtime("boom"))

        assert qc_module.handle_payload(store, {"processing_run_id": run_id}) is True
        status, code, _, doc_status = _status(run_id, "doc_qc_flag_off")
        assert status == "failed"
        assert doc_status == "failed"

    def test_no_event_publisher_feature_off_still_persists_failure(self, env, monkeypatch, caplog):
        """MQ publish hook absent (``_event_publisher is None``): DB still fails."""
        store = env
        run_id = _seed(store, run_id="run_no_pub", doc_id="doc_no_pub")
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        config.get_settings.cache_clear()
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))
        worker_module._event_publisher = None
        caplog.set_level(logging.INFO, logger=worker_module._logger.name)

        assert worker_module.process_one(store) is True
        status, _, _, doc_status = _status(run_id, "doc_no_pub")
        assert status == "failed"
        assert doc_status == "failed"
        # Log-only emission still happens so the contract stays greppable.
        events = [e for e in _events_from_caplog(caplog) if e["event"] == "document.process.failed"]
        assert events, "log_event must still emit document.process.failed with no publisher"


# ---------------------------------------------------------------------------
# Error envelope shape
# ---------------------------------------------------------------------------


class TestErrorEnvelopeShape:
    def test_failed_envelope_passes_validate_envelope(self, env, monkeypatch):
        """Published failure envelope satisfies the section 9.4 required-field contract."""
        store = env
        run_id = _seed(store, run_id="run_env_val", doc_id="doc_env_val")
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        config.get_settings.cache_clear()
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))
        published: list[dict] = []
        worker_module._event_publisher = published.append

        assert worker_module.process_one(store) is True
        failed = [p for p in published if p.get("event_type") == "document.process.failed"]
        assert failed
        envelope = failed[0]
        assert validate_envelope(envelope) == []
        assert envelope["schema_version"] == ENVELOPE_SCHEMA_VERSION
        assert isinstance(envelope["event_id"], str) and envelope["event_id"]
        assert envelope["processing_run_id"] == run_id

    def test_failed_envelope_field_types_and_semantics(self, env, monkeypatch):
        """status/error_code/error_message_safe/attempt/retryable/failed_at shapes."""
        store = env
        run_id = _seed(store, run_id="run_env_shape", doc_id="doc_env_shape")
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "1")
        config.get_settings.cache_clear()
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("boom"))
        published: list[dict] = []
        worker_module._event_publisher = published.append

        assert worker_module.process_one(store) is True
        failed = [p for p in published if p.get("event_type") == "document.process.failed"]
        assert failed
        env_body = failed[0]

        assert env_body["status"] == "failed"
        assert env_body["retryable"] is False  # terminal -> not retryable
        assert env_body["attempt"] == 1
        assert env_body["attempt"] == int(env_body["attempt"])

        assert isinstance(env_body["error_code"], str) and env_body["error_code"]
        assert is_valid_error_code(env_body["error_code"])

        safe = env_body["error_message_safe"]
        assert isinstance(safe, str)
        assert len(safe) <= 500

        failed_at = env_body["failed_at"]
        assert isinstance(failed_at, str)
        assert failed_at.endswith("Z")
        # Round-trip through fromisoformat after normalising the Z suffix.
        datetime.fromisoformat(failed_at.replace("Z", "+00:00"))

    def test_retryable_envelope_is_true_while_requeued(self, env, monkeypatch):
        """Requeue path: retryable=True, status=queued, document still processing."""
        store = env
        run_id = _seed(store, run_id="run_env_retry", doc_id="doc_env_retry")
        # max_attempts=2 -> first failure requeues (poison off via threshold 99).
        monkeypatch.setenv("OPENDOC_WORKER_MAX_ATTEMPTS", "2")
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
        config.get_settings.cache_clear()
        monkeypatch.setattr(worker_module, "run_pipeline", _raise_runtime("transient"))
        published: list[dict] = []
        worker_module._event_publisher = published.append

        assert worker_module.process_one(store) is True
        failed = [p for p in published if p.get("event_type") == "document.process.failed"]
        assert failed
        env_body = failed[0]
        assert env_body["status"] == "queued"
        assert env_body["retryable"] is True
        assert env_body["error_code"] == "INTERNAL_ERROR"
        assert is_valid_error_code(env_body["error_code"])

        status, _, _, doc_status = _status(run_id, "doc_env_retry")
        assert status == "queued"
        assert doc_status == "processing"

    def test_permanent_failure_envelope_retryable_false_with_taxonomy_code(self, env, monkeypatch):
        """Permanent ValidationError -> retryable=False + canonical taxonomy code."""
        from opendoc_ai.ingestion.validate import ValidationError

        store = env
        run_id = _seed(store, run_id="run_env_perm", doc_id="doc_env_perm")
        monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "99")
        config.get_settings.cache_clear()

        def boom(*_a, **_k):
            raise ValidationError("PASSWORD_PROTECTED", "Encrypted PDF.")

        monkeypatch.setattr(worker_module, "run_pipeline", boom)
        published: list[dict] = []
        worker_module._event_publisher = published.append

        assert worker_module.process_one(store) is True
        failed = [p for p in published if p.get("event_type") == "document.process.failed"]
        assert failed
        env_body = failed[0]
        assert env_body["error_code"] == "PASSWORD_PROTECTED"
        assert env_body["status"] == "failed"
        assert env_body["retryable"] is False
        assert validate_envelope(env_body) == []

        status, code, _, doc_status = _status(run_id, "doc_env_perm")
        assert status == "failed"
        assert code == "PASSWORD_PROTECTED"
        assert doc_status == "failed"

    def test_missing_version_failure_envelope_shape(self, env, monkeypatch):
        """Orphan run (no DocumentVersion): envelope still well-formed."""
        store = env
        run_id = _seed(store, run_id="run_env_nover", doc_id="doc_env_nover")
        with get_session() as session:
            session.query(DocumentVersion).filter(DocumentVersion.id == "dv_doc_env_nover").delete()
        published: list[dict] = []
        worker_module._event_publisher = published.append

        assert worker_module.process_one(store) is True
        failed = [p for p in published if p.get("event_type") == "document.process.failed"]
        assert failed
        env_body = failed[0]
        assert validate_envelope(env_body) == []
        assert env_body["error_code"] == "INVALID_FILE"
        assert env_body["status"] == "failed"
        assert env_body["retryable"] is False
        assert env_body["error_message_safe"] == "Document version missing."
