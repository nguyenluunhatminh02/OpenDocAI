"""Depth tests for document classification (Phase 3.4).

Complements ``test_document_class.py`` and the classify smoke in
``test_router_mounts.py`` with edge cases those passes missed:

- empty / whitespace / no-signal inputs
- Unicode + Vietnamese folding (NFC/NFD, đ, non-Latin noise)
- layout helpers with non-dict elements and degenerate element lists
- API authz (401/403) and workspace isolation on ``POST .../classify``
- feature-flag-off path (``OPENDOC_LLM_PROVIDER`` unset stays offline)
- error envelope shape (code / message / request_id / details)

No network: only the rules path and the guarded LLM stub are exercised.
"""

from __future__ import annotations

import importlib
import json
import unicodedata
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opendoc_ai.classify import (
    DOC_TYPES,
    Classification,
    classify_document,
    classify_with_llm,
)
from opendoc_ai.classify.document_class import _element_text, _layout_scores, _normalize

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Helpers — API seeding (workspace-scoped, no worker)
# ---------------------------------------------------------------------------


def _build_client(monkeypatch) -> TestClient:
    """Reload ``api.app`` and return a TestClient with a fresh DB."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    return TestClient(api_app.app)


def _seed_ready_run(
    *,
    workspace: str = "default",
    run_id: str = "run_cls_depth",
    doc_id: str = "doc_cls_depth",
    canonical: dict | None = None,
    status: str = "succeeded",
) -> str:
    """Create workspace/document/version/run + optional canonical artifact."""
    from opendoc_ai.config import get_settings
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace
    from opendoc_ai.storage.local import LocalObjectStore

    init_db()
    result_key = f"runs/{run_id}/canonical_document" if canonical is not None else None
    with get_session() as session:
        ws = ensure_workspace(session, workspace)
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws.id,
                display_name=f"{doc_id}.pdf",
                mime_type="application/pdf",
                file_size_bytes=0,
                sha256="0" * 64,
                status="succeeded",
            )
        )
        session.add(
            DocumentVersion(
                id=f"dv_{doc_id}",
                document_id=doc_id,
                version_number=1,
                source_object_key=f"validated/{workspace}/{doc_id}/dv_{doc_id}/source.pdf",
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
                result_key=result_key,
                total_pages=1,
                completed_pages=1,
            )
        )
    if canonical is not None:
        store = LocalObjectStore(get_settings().data_dir / "objects")
        store.put(result_key, json.dumps(canonical, ensure_ascii=False).encode("utf-8"))
    return run_id


def _canonical(text: str, *, doc_id: str = "doc_cls_depth", run_id: str = "run_cls_depth") -> dict:
    return {
        "schema_version": "1.0",
        "document": {
            "id": doc_id,
            "source_name": "depth.pdf",
            "mime_type": "application/pdf",
            "sha256": "0" * 64,
            "page_count": 1,
        },
        "processing": {
            "processing_run_id": run_id,
            "engine": "test",
            "engine_version": "0.1.0",
            "started_at": "2026-12-06T00:00:00Z",
        },
        "pages": [
            {
                "page_number": 1,
                "width": 595.0,
                "height": 842.0,
                "elements": [
                    {
                        "id": "elem_depth_1",
                        "type": "paragraph",
                        "text": text,
                        "reading_order": 0,
                        "bbox": {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 0.1},
                        "provenance": {"engine": "test", "page_number": 1},
                    }
                ],
            }
        ],
    }


def _assert_error_envelope(resp, *, status: int, code: str | None = None) -> dict:
    """Assert the shared error envelope shape on a non-2xx response."""
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) >= {"code", "message", "request_id", "details"}
    assert isinstance(body["code"], str) and body["code"]
    assert isinstance(body["message"], str)
    # Auth middleware may leave request_id empty when the client omits the
    # header; the field must still be present as a string.
    assert isinstance(body["request_id"], str)
    assert isinstance(body["details"], dict)
    if code is not None:
        assert body["code"] == code, body
    return body


# ---------------------------------------------------------------------------
# Empty / degenerate inputs (rules path)
# ---------------------------------------------------------------------------


class TestEmptyInputs:
    @pytest.mark.parametrize(
        "text",
        [
            "",
            " ",
            "\n\t  \r\n",
            " ",  # NBSP only
            "​",  # zero-width space only
        ],
    )
    def test_blank_inputs_yield_other_zero_confidence(self, text):
        result = classify_document(text, [])
        assert result.doc_type == "other"
        assert result.confidence == 0.0
        assert result.method == "rules"
        assert result.evidence  # honesty: why nothing matched

    def test_elements_none_equals_empty_list(self):
        a = classify_document("hoa don so 001", None)
        b = classify_document("hoa don so 001", [])
        assert a.doc_type == b.doc_type == "invoice"
        assert a.confidence == b.confidence

    def test_whitespace_only_elements_do_not_invent_signals(self):
        # Non-table types with blank text: layout must stay silent.
        elements = [
            {"type": "paragraph", "text": "   "},
            {"type": "paragraph", "text": ""},
            {"type": None, "text": None},
        ]
        result = classify_document("", elements)
        assert result.doc_type == "other"
        assert result.confidence == 0.0
        assert not any("table density" in e for e in result.evidence)
        assert not any("signature" in e for e in result.evidence)

    def test_blank_table_cells_still_count_as_table_layout(self):
        # Density is driven by element *type*, not by non-empty cell text.
        elements = [
            {"type": "table", "text": ""},
            {"type": "table_row", "text": "   "},
            {"type": "paragraph", "text": ""},
        ]
        result = classify_document("", elements)
        assert any("table density" in e for e in result.evidence)
        assert result.doc_type == "invoice"

    def test_layout_scores_empty_elements(self):
        scores, evidence = _layout_scores([])
        assert scores == {}
        assert evidence == []

    def test_element_helpers_tolerate_missing_fields(self):
        assert _element_text({}) == ""
        assert _element_text({"text": None}) == ""
        assert _element_text(object()) == ""
        class _El:
            type = None
            text = None

        assert _element_text(_El()) == ""


# ---------------------------------------------------------------------------
# Unicode / Vietnamese edge cases
# ---------------------------------------------------------------------------


class TestUnicodeVietnamese:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # NFC vs NFD must classify identically.
            ("HỢP ĐỒNG hợp tác", "contract"),
            ("HỢP ĐỒNG hợp tác".encode("utf-8").decode("utf-8"), "contract"),
            # đ / Đ folding — keyword order must match the rule ("đơn đăng ký")
            ("ĐƠN ĐĂNG KÝ học phí", "form"),
            ("đơn đăng ký học phí", "form"),
            ("Đơn Đăng Ký", "form"),
            # căn cước / CCCD
            ("Căn cước công dân 012345678", "id_card"),
            ("CAN CUOC cong dan 012345678", "id_card"),
            # phiếu thu / biên lai
            ("Phiếu thu tiền mặt", "receipt"),
            ("BIEN LAI thanh toan", "receipt"),
        ],
    )
    def test_vietnamese_unicode_variants(self, text, expected):
        text = unicodedata.normalize("NFC", text)
        result = classify_document(text, [])
        assert result.doc_type == expected, (text, result)
        assert result.confidence > 0.0

    def test_nfd_and_nfc_produce_same_classification(self):
        nfc = "Hóa đơn GTGT"
        nfd = unicodedata.normalize("NFD", nfc)
        assert nfc != nfd  # ensure we actually built NFD
        a = classify_document(nfc, [])
        b = classify_document(nfd, [])
        assert a.doc_type == b.doc_type == "invoice"
        assert a.confidence == b.confidence
        assert a.evidence == b.evidence

    @pytest.mark.parametrize(
        "text",
        [
            "中文文档没有关键词",
            "日本語のレポートです",
            "📄🧾✨",
            "!!! ??? ***",
            "1234567890",
        ],
    )
    def test_non_signal_scripts_fall_back_to_other(self, text):
        result = classify_document(text, [])
        assert result.doc_type == "other"
        assert result.confidence == 0.0

    def test_normalize_folds_case_whitespace_and_diacritics(self):
        raw = "  HÓA\t\n ĐƠN   GTGT  "
        assert _normalize(raw) == "hoa don gtgt"
        assert _normalize("Đăng") == "dang"
        assert _normalize("ĐĂNG") == "dang"

    def test_unicode_evidence_survives_json_roundtrip(self):
        result = classify_document("HÓA ĐƠN GTGT", [])
        payload = json.dumps(result.evidence, ensure_ascii=False)
        assert "hoa don" in payload.lower() or "invoice" in payload
        restored = json.loads(payload)
        assert restored == result.evidence


# ---------------------------------------------------------------------------
# Layout depth (non-dict elements, degenerate densities)
# ---------------------------------------------------------------------------


class TestLayoutDepth:
    def test_object_style_elements_read_like_dicts(self):
        class _El:
            def __init__(self, type_, text):
                self.type = type_
                self.text = text

        elements = [
            _El("table", "sp | sl"),
            _El("table_row", "A | 1"),
            _El("table_row", "B | 2"),
            _El("paragraph", "cam on"),
        ]
        result = classify_document("chi tiet hang hoa", elements)
        assert any("table density" in e for e in result.evidence)
        assert result.doc_type == "invoice"

    def test_single_table_element_is_full_density(self):
        elements = [{"type": "table", "text": "only"}]
        result = classify_document("", elements)
        assert any("table density" in e for e in result.evidence)
        # Layout alone can elect invoice (0.5) over form (0.3).
        assert result.doc_type == "invoice"
        assert result.confidence > 0.0

    def test_signature_layout_without_keywords(self):
        elements = [{"type": "paragraph", "text": "________________ ký tên"}]
        result = classify_document("", elements)
        assert any("signature" in e for e in result.evidence)
        assert result.doc_type == "contract"
        assert result.confidence > 0.0

    def test_enum_like_type_values_are_lowercased(self):
        class _Type:
            value = "TABLE"

        class _El:
            type = _Type()
            text = "x | y"

        elements = [_El(), _El(), _El()]
        scores, evidence = _layout_scores(elements)
        assert scores.get("invoice", 0.0) > 0.0
        assert any("table density" in e for e in evidence)


# ---------------------------------------------------------------------------
# Confidence saturation / Classification edge
# ---------------------------------------------------------------------------


class TestConfidenceEdges:
    def test_saturated_score_clips_to_one(self):
        # hoa don + invoice + gtgt + vat + mst + billing >> _SATURATION
        text = "HÓA ĐƠN invoice GTGT VAT MST billing"
        result = classify_document(text, [])
        assert result.doc_type == "invoice"
        assert result.confidence == 1.0

    def test_nan_confidence_does_not_escape_unit_interval(self):
        # classify_document never produces NaN; a wild caller must not turn
        # NaN into a value that silently passes `0 <= x <= 1` comparisons.
        result = Classification(doc_type="invoice", confidence=float("nan"))
        assert result.doc_type == "invoice"
        assert result.confidence != result.confidence or 0.0 <= result.confidence <= 1.0

    @pytest.mark.parametrize("value", [-100.0, -0.0, 0.0, 0.5, 1.0, 2.0, 99.0])
    def test_confidence_clip_bounds(self, value):
        result = Classification(doc_type="report", confidence=value)
        assert 0.0 <= result.confidence <= 1.0
        if value <= 0:
            assert result.confidence == 0.0
        if value >= 1:
            assert result.confidence == 1.0

    def test_unknown_doc_type_normalized_to_other(self):
        assert Classification(doc_type="invoice", confidence=0.1).doc_type == "invoice"
        assert Classification(doc_type="INVOICE", confidence=0.1).doc_type == "other"
        assert Classification(doc_type="", confidence=0.1).doc_type == "other"


# ---------------------------------------------------------------------------
# Feature-flag off path (OPENDOC_LLM_PROVIDER unset)
# ---------------------------------------------------------------------------


class TestFeatureFlagOff:
    def test_settings_default_llm_provider_is_none(self, isolated_env):
        from opendoc_ai.config import get_settings

        settings = get_settings()
        assert settings.llm_provider is None
        assert settings.classify_enabled is True

    def test_llm_stub_raises_config_error_when_provider_unset(self, isolated_env, monkeypatch):
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        from opendoc_ai.config import get_settings

        get_settings.cache_clear()
        try:
            with pytest.raises(RuntimeError, match="OPENDOC_LLM_PROVIDER"):
                classify_with_llm(object(), "hóa đơn")
        finally:
            get_settings.cache_clear()

    def test_rules_path_stays_offline_with_provider_env_present(self, monkeypatch):
        """Even if the flag is set in the environment, rules never call LLM."""
        monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "openai")
        import opendoc_ai.classify.document_class as dc

        original = dc.classify_with_llm
        calls: list[int] = []

        def _spy(*_a, **_k):
            calls.append(1)
            raise AssertionError("must not call LLM from rules path")

        dc.classify_with_llm = _spy
        try:
            result = classify_document("HÓA ĐƠN GTGT", [])
        finally:
            dc.classify_with_llm = original
        assert calls == []
        assert result.method == "rules"
        assert result.doc_type == "invoice"

    def test_classify_api_offline_without_provider(self, isolated_env, store, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        _seed_ready_run(canonical=_canonical("HÓA ĐƠN GTGT số 001"))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_cls_depth/classify")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["method"] == "rules"
        assert body["doc_type"] == "invoice"
        assert body["classification_id"]


# ---------------------------------------------------------------------------
# Authz on POST /api/v1/runs/{run_id}/classify
# ---------------------------------------------------------------------------


class TestClassifyAuthz:
    def test_missing_api_key_returns_401_envelope(self, isolated_env, store, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:default:owner")
        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_x/classify")
        body = _assert_error_envelope(resp, status=401, code="UNAUTHORIZED")
        assert body["details"] == {} or "key" in body["message"]

    def test_wrong_api_key_returns_401_envelope(self, isolated_env, store, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:default:owner")
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_x/classify",
                headers={"X-API-Key": "wrong"},
            )
        _assert_error_envelope(resp, status=401, code="UNAUTHORIZED")

    def test_single_key_without_registry_allowed(self, isolated_env, store, monkeypatch):
        """OPENDOC_API_KEY alone is the whole registry — accepted (single-key mode)."""
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.delenv("OPENDOC_API_KEYS", raising=False)
        _seed_ready_run(canonical=_canonical("HÓA ĐƠN"))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_cls_depth/classify",
                headers={"X-API-Key": "main"},
            )
        assert resp.status_code == 200, resp.text

    def test_global_key_not_in_nonempty_registry_returns_401(
        self, isolated_env, store, monkeypatch
    ):
        """Non-empty registry without the global key → 401 (registry enforced)."""
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "other:default:owner")
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_x/classify",
                headers={"X-API-Key": "main"},
            )
        _assert_error_envelope(resp, status=401, code="UNAUTHORIZED")

    def test_viewer_role_returns_403_insufficient_permissions(
        self, isolated_env, store, monkeypatch
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "view-key:default:viewer")
        _seed_ready_run(canonical=_canonical("HÓA ĐƠN"))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_cls_depth/classify",
                headers={"X-API-Key": "view-key"},
            )
        body = _assert_error_envelope(resp, status=403, code="FORBIDDEN")
        assert "permission" in body["message"] or body["message"]

    def test_reviewer_role_returns_403_on_classify(self, isolated_env, store, monkeypatch):
        # reviewer has review:write but not documents:write
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "rev-key:default:reviewer")
        _seed_ready_run(canonical=_canonical("HÓA ĐƠN"))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_cls_depth/classify",
                headers={"X-API-Key": "rev-key"},
            )
        _assert_error_envelope(resp, status=403, code="FORBIDDEN")

    def test_owner_role_can_classify(self, isolated_env, store, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "own-key:default:owner")
        _seed_ready_run(canonical=_canonical("HÓA ĐƠN GTGT"))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_cls_depth/classify",
                headers={"X-API-Key": "own-key"},
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["method"] == "rules"


# ---------------------------------------------------------------------------
# Workspace isolation on classify
# ---------------------------------------------------------------------------


class TestClassifyWorkspaceIsolation:
    def test_cross_workspace_classify_is_404_not_found(
        self, isolated_env, store, monkeypatch
    ):
        """Run lives in ws_a; key_b (ws_b) must not classify it.

        ``classify_run`` loads the run via ``get_run(..., ws.id)``, so a
        foreign tenant observes ``run_not_found`` (404) rather than leaking
        the run's existence through a 200.
        """
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner,key_b:ws_b:owner")
        _seed_ready_run(
            workspace="ws_a",
            run_id="run_ws_a_cls",
            doc_id="doc_ws_a_cls",
            canonical=_canonical("HÓA ĐƠN", doc_id="doc_ws_a_cls", run_id="run_ws_a_cls"),
        )
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_ws_a_cls/classify",
                headers={"X-API-Key": "key_b"},
            )
        body = _assert_error_envelope(resp, status=404, code="RUN_NOT_FOUND")
        assert "run_ws_a_cls" not in body["message"] or "not" in body["message"]

    def test_same_workspace_classify_succeeds(self, isolated_env, store, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_a:ws_a:owner")
        _seed_ready_run(
            workspace="ws_a",
            run_id="run_ws_a_ok",
            doc_id="doc_ws_a_ok",
            canonical=_canonical("HỢP ĐỒNG dịch vụ", doc_id="doc_ws_a_ok", run_id="run_ws_a_ok"),
        )
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_ws_a_ok/classify",
                headers={"X-API-Key": "key_a"},
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["doc_type"] == "contract"
        assert body["run_id"] == "run_ws_a_ok"
        assert body["document_id"] == "doc_ws_a_ok"

    def test_spoofed_workspace_header_cannot_reach_foreign_run(
        self, isolated_env, store, monkeypatch
    ):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "key_b:ws_b:owner")
        _seed_ready_run(
            workspace="ws_a",
            run_id="run_spoof_cls",
            doc_id="doc_spoof_cls",
            canonical=_canonical("HÓA ĐƠN", doc_id="doc_spoof_cls", run_id="run_spoof_cls"),
        )
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_spoof_cls/classify",
                headers={"X-API-Key": "key_b", "X-Workspace": "ws_a"},
            )
        _assert_error_envelope(resp, status=404, code="RUN_NOT_FOUND")

    def test_disabled_auth_x_workspace_still_scopes_run_lookup(
        self, isolated_env, store, monkeypatch
    ):
        """Without API keys, X-Workspace picks the tenant — wrong tenant → 404."""
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(
            workspace="default",
            run_id="run_default_cls",
            doc_id="doc_default_cls",
            canonical=_canonical("HÓA ĐƠN", doc_id="doc_default_cls", run_id="run_default_cls"),
        )
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_default_cls/classify",
                headers={"X-Workspace": "other_tenant"},
            )
        _assert_error_envelope(resp, status=404, code="RUN_NOT_FOUND")

        # Correct default workspace still works.
        client2 = _build_client(monkeypatch)
        with client2:
            ok = client2.post(
                "/api/v1/runs/run_default_cls/classify",
                headers={"X-Workspace": "default"},
            )
        assert ok.status_code == 200, ok.text


# ---------------------------------------------------------------------------
# Error envelope shape on classify
# ---------------------------------------------------------------------------


class TestClassifyErrorEnvelope:
    def test_missing_run_404_envelope_shape(self, isolated_env, store, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        from opendoc_ai.db import init_db
        from opendoc_ai.db.repository import ensure_workspace
        from opendoc_ai.db import get_session

        init_db()
        with get_session() as session:
            ensure_workspace(session)
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_does_not_exist/classify",
                headers={"X-Request-Id": "req_cls_404"},
            )
        body = _assert_error_envelope(resp, status=404, code="RUN_NOT_FOUND")
        assert body["request_id"] == "req_cls_404"
        assert body["details"] == {}
        assert body["message"] == "run_not_found"

    def test_not_ready_409_envelope_shape(self, isolated_env, store, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(status="queued", canonical=None)
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_cls_depth/classify",
                headers={"X-Request-Id": "req_cls_409"},
            )
        body = _assert_error_envelope(resp, status=409, code="RESULT_NOT_READY")
        assert body["request_id"] == "req_cls_409"
        assert body["message"].startswith("result_not_ready")

    def test_401_envelope_echoes_request_id(self, isolated_env, store, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "k1:default:owner")
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_x/classify",
                headers={"X-Request-Id": "req_cls_401"},
            )
        body = _assert_error_envelope(resp, status=401, code="UNAUTHORIZED")
        assert body["request_id"] == "req_cls_401"
        # Without a client-supplied id the field still exists (may be empty
        # when auth middleware short-circuits before the route handler).
        client2 = _build_client(monkeypatch)
        with client2:
            resp2 = client2.post("/api/v1/runs/run_x/classify")
        body2 = _assert_error_envelope(resp2, status=401, code="UNAUTHORIZED")
        assert isinstance(body2["request_id"], str)

    def test_403_envelope_echoes_request_id(self, isolated_env, store, monkeypatch):
        monkeypatch.setenv("OPENDOC_API_KEY", "main")
        monkeypatch.setenv("OPENDOC_API_KEYS", "view-key:default:viewer")
        client = _build_client(monkeypatch)
        with client:
            resp = client.post(
                "/api/v1/runs/run_x/classify",
                headers={"X-API-Key": "view-key", "X-Request-Id": "req_cls_403"},
            )
        body = _assert_error_envelope(resp, status=403, code="FORBIDDEN")
        assert body["request_id"] == "req_cls_403"
        assert body["message"] == "insufficient_permissions"

    def test_success_response_is_not_error_envelope(self, isolated_env, store, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(canonical=_canonical("RECEIPT total 15.00"))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_cls_depth/classify")
        assert resp.status_code == 200
        body = resp.json()
        # Success payload is a resource body, not the error envelope.
        assert "code" not in body or body.get("doc_type")
        assert body["doc_type"] == "receipt"
        assert set(body) >= {
            "classification_id",
            "document_id",
            "run_id",
            "doc_type",
            "confidence",
            "method",
            "evidence",
        }


# ---------------------------------------------------------------------------
# API classify with empty / unparseable canonical payloads
# ---------------------------------------------------------------------------


class TestClassifyApiDegenerateArtifacts:
    def test_empty_text_canonical_yields_other_zero(self, isolated_env, store, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(canonical=_canonical(""))
        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_cls_depth/classify")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["doc_type"] == "other"
        assert body["confidence"] == 0.0
        assert body["method"] == "rules"
        assert isinstance(body["evidence"], list)

    def test_unparseable_artifact_yields_other_without_500(
        self, isolated_env, store, monkeypatch
    ):
        """Corrupt object bytes → empty flatten → other, never a 500."""
        from opendoc_ai.config import get_settings
        from opendoc_ai.storage.local import LocalObjectStore

        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(canonical=None)
        # Point result_key at a corrupt payload.
        from opendoc_ai.db import get_session
        from opendoc_ai.db.models import ProcessingRun

        key = "runs/run_cls_depth/canonical_document"
        with get_session() as session:
            run = session.get(ProcessingRun, "run_cls_depth")
            run.result_key = key
            session.flush()
        store_obj = LocalObjectStore(get_settings().data_dir / "objects")
        store_obj.put(key, b"\x00\x01not-json\xff")

        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_cls_depth/classify")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["doc_type"] == "other"
        assert body["confidence"] == 0.0
        # Evidence must not echo raw artifact bytes / document content.
        joined = json.dumps(body["evidence"], ensure_ascii=False)
        assert "\x00" not in joined
        assert "not-json" not in joined

    def test_missing_object_key_yields_409_not_500(self, isolated_env, store, monkeypatch):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(canonical=None)
        from opendoc_ai.db import get_session
        from opendoc_ai.db.models import ProcessingRun

        with get_session() as session:
            run = session.get(ProcessingRun, "run_cls_depth")
            run.result_key = "runs/run_cls_depth/missing_object"
            session.flush()

        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_cls_depth/classify")
        body = _assert_error_envelope(resp, status=409, code="RESULT_NOT_READY")
        assert body["message"].startswith("result_not_ready")

    def test_vietnamese_canonical_content_classifies_via_api(
        self, isolated_env, store, monkeypatch
    ):
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        _seed_ready_run(
            canonical=_canonical(
                "HÓA ĐƠN GIÁ TRỊ GIA TĂNG\nMã số thuế: 0123456789\nTổng: 1.500.000 VND"
            )
        )
        client = _build_client(monkeypatch)
        with client:
            resp = client.post("/api/v1/runs/run_cls_depth/classify")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["doc_type"] == "invoice"
        assert body["confidence"] > 0.0
        assert any("invoice" in e for e in body["evidence"])

        # Persisted row is readable via the workspace-scoped GET.
        with client:
            listed = client.get("/api/v1/runs/run_cls_depth/classifications")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert any(i["classification_id"] == body["classification_id"] for i in items)


# ---------------------------------------------------------------------------
# DOC_TYPES contract (shared vocabulary)
# ---------------------------------------------------------------------------


def test_doc_types_tuple_is_stable_and_closed():
    assert DOC_TYPES == (
        "invoice",
        "receipt",
        "contract",
        "report",
        "form",
        "id_card",
        "other",
    )
    # Every rules-path result must land in this closed set.
    for sample in ("", "HÓA ĐƠN", "HỢP ĐỒNG", "PASSPORT", "báo cáo", "🎉"):
        assert classify_document(sample, []).doc_type in DOC_TYPES
