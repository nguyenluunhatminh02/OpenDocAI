"""TEST-DEPTH: pipeline-llm edge cases missed by the first pass.

Complements ``test_pipeline_llm.py`` (first-pass wiring) and
``test_llm_pipeline_gate_depth.py`` (gate-level depth) with:

- empty inputs driven through the *real* gate (blank.pdf, provider on ->
  skipped envelope, zero network; provider off -> no extraction keys),
- unicode / Vietnamese end-to-end: a real Vietnamese PDF through
  ``run_pipeline`` with the real gate and a mocked chat call, plus an
  NFC/NFD conflict at the merge layer,
- feature-flag off path at pipeline level (env provider ignored when
  ``Settings.llm_provider`` is explicitly None; empty-string provider;
  gate returning ``None`` / ``{}``),
- workspace isolation and authz on ``/api/v1/runs/{run_id}/artifacts``
  and ``/api/v1/runs/{run_id}/result`` (principal workspace, not the
  spoofable ``X-Workspace`` header),
- error envelope exact shape (``code``/``message``/``request_id``/
  ``details``) including request-id echo.

No network: provider-on tests either short-circuit before the HTTP client
or patch ``llm_gate.LlmClient.chat_completion`` / ``httpx.Client``.
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from unittest.mock import patch

import pytest

from opendoc_ai.config import Settings
from opendoc_ai.pipeline import run_pipeline

FIXTURES = Path(__file__).parent / "fixtures"

# DejaVu ships full Vietnamese coverage; guard so a font-less host skips
# instead of producing mojibake that would fail the assertions.
_VI_FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

VI_LINES = [
    "HÓA ĐƠN GIÁ TRỊ GIA TĂNG",
    "Công ty TNHH Ánh Dương",
    "Tổng cộng: 1.500.000 VNĐ",
    "Số: INV-2024/001",
]


@pytest.fixture()
def no_llm_provider(monkeypatch):
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("OPENDOC_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENDOC_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("OPENDOC_EXTRACT_SCHEMA", raising=False)


def _settings(tmp_path, **kwargs) -> Settings:
    kwargs.setdefault("enable_ocr", False)
    kwargs.setdefault("data_dir", tmp_path)
    return Settings(**kwargs)


def _run(source: Path, tmp_path, *, document_id: str, processing_run_id: str, settings: Settings):
    return run_pipeline(
        source,
        document_id=document_id,
        processing_run_id=processing_run_id,
        settings=settings,
    )


def _on_settings(tmp_path, **kwargs) -> Settings:
    kwargs.setdefault("llm_provider", "openai-compatible")
    kwargs.setdefault("llm_api_key", "depth-test-key")
    kwargs.setdefault("llm_base_url", "http://127.0.0.1:9/v1")
    return _settings(tmp_path, **kwargs)


def _make_vi_pdf(path: Path) -> Path:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    y = 72.0
    for line in VI_LINES:
        page.insert_text((72, y), line, fontsize=12, fontname="dejavu", fontfile=str(_VI_FONT))
        y += 18
    doc.save(str(path))
    doc.close()
    return path


def _chat(payload: dict) -> dict:
    return {
        "choices": [
            {"message": {"content": json.dumps(payload, ensure_ascii=False)}}
        ]
    }


def _assert_envelope(body: dict, *, code: str, message: str | None = None) -> None:
    """Exact shared error-envelope shape used by ``api.app._error``."""
    assert set(body) == {"code", "message", "request_id", "details"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]
    if message is not None:
        assert body["message"] == message
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["details"], dict)


# ---------------------------------------------------------------------------
# Empty inputs through the real gate (pipeline level)
# ---------------------------------------------------------------------------


def test_blank_pdf_provider_on_real_gate_skips_without_network(
    tmp_path, no_llm_provider
):
    """Provider configured + empty document: real gate short-circuits to the
    skipped envelope before any HTTP client is constructed."""
    from opendoc_ai.extraction import llm_gate

    settings = _on_settings(tmp_path)

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_client_cls:
        result = _run(
            FIXTURES / "blank.pdf",
            tmp_path,
            document_id="doc_blank_on",
            processing_run_id="run_blank_on",
            settings=settings,
        )

    mock_client_cls.assert_not_called()
    assert "extraction_llm" in result.artifacts
    payload = json.loads(result.artifacts["extraction_llm"].decode("utf-8"))
    assert payload == {"llm": {"status": "skipped", "reason": "empty_document"}}
    # Folded into ``extraction`` as well (same bytes).
    assert result.artifacts["extraction"] == result.artifacts["extraction_llm"]
    # Baseline artifacts still present; run is healthy.
    assert "canonical_document" in result.artifacts
    assert "manifest" in result.artifacts
    assert result.document.document.page_count >= 1
    # Gate module importable and flag was actually on (settings source of truth).
    assert settings.llm_provider == "openai-compatible"
    assert llm_gate.DEFAULT_FIELD_HINTS  # sanity: gate module exercised


def test_blank_pdf_provider_off_no_extraction_keys(tmp_path, no_llm_provider):
    """Empty document + feature flag off: neither extraction artifact exists."""
    settings = _settings(tmp_path)

    result = _run(
        FIXTURES / "blank.pdf",
        tmp_path,
        document_id="doc_blank_off",
        processing_run_id="run_blank_off",
        settings=settings,
    )

    assert "extraction_llm" not in result.artifacts
    assert "extraction" not in result.artifacts
    assert "canonical_document" in result.artifacts
    assert "markdown" in result.artifacts


# ---------------------------------------------------------------------------
# Feature-flag off path (pipeline level, real Settings)
# ---------------------------------------------------------------------------


def test_env_provider_ignored_when_settings_explicitly_disabled(
    tmp_path, no_llm_provider, monkeypatch
):
    """``OPENDOC_LLM_PROVIDER`` in the environment must not enable the gate
    when the Settings object passed to the pipeline has ``llm_provider=None``
    (settings is the single source of truth per run)."""
    monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("OPENDOC_LLM_API_KEY", "env-must-not-win")

    settings = _settings(tmp_path, llm_provider=None)
    assert settings.llm_provider is None  # explicit None beats env

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_client_cls:
        result = _run(
            FIXTURES / "simple.pdf",
            tmp_path,
            document_id="doc_env_off",
            processing_run_id="run_env_off",
            settings=settings,
        )

    mock_client_cls.assert_not_called()
    assert "extraction_llm" not in result.artifacts
    assert "extraction" not in result.artifacts


def test_empty_string_provider_is_flag_off(tmp_path, no_llm_provider):
    """``llm_provider=""`` is falsy -> gate disabled, no extraction keys."""
    settings = _settings(tmp_path, llm_provider="")
    assert settings.llm_provider == ""

    result = _run(
        FIXTURES / "simple.pdf",
        tmp_path,
        document_id="doc_empty_flag",
        processing_run_id="run_empty_flag",
        settings=settings,
    )

    assert "extraction_llm" not in result.artifacts
    assert "extraction" not in result.artifacts


def test_gate_returning_none_produces_no_extraction_artifacts(
    tmp_path, no_llm_provider, monkeypatch
):
    """Provider on, but the gate yields ``None`` (its documented 'disabled'
    result): pipeline must not invent extraction artifacts."""
    from opendoc_ai.extraction import llm_gate

    settings = _on_settings(tmp_path)
    monkeypatch.setattr(
        llm_gate, "maybe_llm_extract", lambda *args, **kwargs: None
    )

    result = _run(
        FIXTURES / "simple.pdf",
        tmp_path,
        document_id="doc_gate_none",
        processing_run_id="run_gate_none",
        settings=settings,
    )

    assert "extraction_llm" not in result.artifacts
    assert "extraction" not in result.artifacts
    assert "canonical_document" in result.artifacts


def test_gate_returning_empty_dict_still_writes_artifacts(
    tmp_path, no_llm_provider, monkeypatch
):
    """``{}`` is falsy but not ``None`` — the pipeline's ``is not None``
    guard must still persist both extraction artifacts (empty JSON object)."""
    from opendoc_ai.extraction import llm_gate

    settings = _on_settings(tmp_path)
    monkeypatch.setattr(llm_gate, "maybe_llm_extract", lambda *args, **kwargs: {})

    result = _run(
        FIXTURES / "simple.pdf",
        tmp_path,
        document_id="doc_gate_empty_dict",
        processing_run_id="run_gate_empty_dict",
        settings=settings,
    )

    assert result.artifacts["extraction_llm"] == b"{}"
    assert result.artifacts["extraction"] == b"{}"


# ---------------------------------------------------------------------------
# Unicode / Vietnamese end-to-end (real gate, mocked chat)
# ---------------------------------------------------------------------------


def test_vietnamese_pdf_through_pipeline_real_gate(tmp_path, no_llm_provider):
    """Vietnamese PDF text reaches the prompt intact and returned values
    survive into the artifact as raw UTF-8 (ensure_ascii=False)."""
    if not _VI_FONT.is_file():
        pytest.skip("DejaVuSans font not available")
    from opendoc_ai.extraction import llm_gate

    vi_pdf = _make_vi_pdf(tmp_path / "vi_invoice.pdf")
    settings = _on_settings(tmp_path)
    captured: dict = {}

    def fake_chat(self, messages, **kwargs):
        captured["messages"] = messages
        return _chat(
            {
                "vendor": "Công ty TNHH Ánh Dương",
                "total": "1.500.000 VNĐ",
            }
        )

    with patch.object(llm_gate.LlmClient, "chat_completion", fake_chat):
        result = _run(
            vi_pdf,
            tmp_path,
            document_id="doc_vi_e2e",
            processing_run_id="run_vi_e2e",
            settings=settings,
        )

    # Document text (from the PDF) reaches the prompt byte-for-byte.
    user_msg = captured["messages"][1]["content"]
    for line in VI_LINES:
        assert line in user_msg

    raw = result.artifacts["extraction_llm"].decode("utf-8")
    # Raw UTF-8, not \uXXXX escapes.
    assert "Công ty TNHH Ánh Dương" in raw
    assert "1.500.000 VNĐ" in raw
    assert "\\u1ed9" not in raw  # ô would be escaped if ensure_ascii=True

    payload = json.loads(raw)
    assert payload["vendor"]["value"] == "Công ty TNHH Ánh Dương"
    assert payload["vendor"]["source"] == "llm"
    assert payload["total"]["value"] == "1.500.000 VNĐ"
    assert payload["llm"] == {"status": "success", "fields_extracted": 2}
    # Folded copy identical.
    assert result.artifacts["extraction"] == result.artifacts["extraction_llm"]

    # Per-page language detection classified the Vietnamese text.
    assert "vi" in result.document.document.languages
    # Canonical document keeps the original Unicode element text.
    texts = [el.text for page in result.document.pages for el in page.elements]
    assert any("HÓA ĐƠN" in t for t in texts)


def test_nfc_rule_value_conflicts_with_nfd_llm_value(tmp_path, no_llm_provider):
    """NFC rule value vs NFD LLM value: plain string inequality triggers the
    conflict path — rule value kept, NFD form preserved under ``llm_value``."""
    from opendoc_ai.extraction import llm_gate

    nfc = unicodedata.normalize("NFC", "Hóa đơn")
    nfd = unicodedata.normalize("NFD", "Hóa đơn")
    assert nfc != nfd  # precondition: forms actually differ

    settings = _on_settings(tmp_path)
    kie = {"vendor": {"value": nfc, "status": "found", "source": "rules"}}

    with patch.object(
        llm_gate.LlmClient,
        "chat_completion",
        return_value=_chat({"vendor": nfd}),
    ):
        result = llm_gate.maybe_llm_extract(settings, "Hóa đơn số 1", kie)

    assert result["vendor"]["value"] == nfc
    assert result["vendor"]["source"] == "rules"
    assert result["vendor"]["llm_value"] == nfd
    assert result["llm"]["status"] == "success"


# ---------------------------------------------------------------------------
# Pipeline-level isolation between runs
# ---------------------------------------------------------------------------


def test_two_pipeline_runs_do_not_share_llm_state(tmp_path, no_llm_provider):
    """Sequential runs with distinct ids: each extraction_llm payload holds
    only its own fields; manifests carry their own processing_run_id."""
    from opendoc_ai.extraction import llm_gate

    settings = _on_settings(tmp_path)
    responses = [
        _chat({"invoice_number": "INV-A"}),
        _chat({"vendor": "ACME B"}),
    ]

    with patch.object(
        llm_gate.LlmClient, "chat_completion", side_effect=responses
    ):
        r1 = _run(
            FIXTURES / "simple.pdf",
            tmp_path,
            document_id="doc_iso_a",
            processing_run_id="run_iso_a",
            settings=settings,
        )
        r2 = _run(
            FIXTURES / "simple.pdf",
            tmp_path,
            document_id="doc_iso_b",
            processing_run_id="run_iso_b",
            settings=settings,
        )

    p1 = json.loads(r1.artifacts["extraction_llm"].decode("utf-8"))
    p2 = json.loads(r2.artifacts["extraction_llm"].decode("utf-8"))

    assert "invoice_number" in p1 and "vendor" not in p1
    assert p1["invoice_number"]["value"] == "INV-A"
    assert "vendor" in p2 and "invoice_number" not in p2
    assert p2["vendor"]["value"] == "ACME B"

    m1 = json.loads(r1.artifacts["manifest"].decode("utf-8"))
    m2 = json.loads(r2.artifacts["manifest"].decode("utf-8"))
    assert m1["processing_run_id"] == "run_iso_a"
    assert m2["processing_run_id"] == "run_iso_b"

    c1 = json.loads(r1.artifacts["canonical_document"].decode("utf-8"))
    c2 = json.loads(r2.artifacts["canonical_document"].decode("utf-8"))
    assert c1["document"]["id"] == "doc_iso_a"
    assert c2["document"]["id"] == "doc_iso_b"


# ---------------------------------------------------------------------------
# Workspace isolation on run artifacts / result (API)
# ---------------------------------------------------------------------------


def test_artifacts_cross_workspace_404_envelope(app_client, make_run):
    """A run owned by the default workspace is invisible to another
    workspace: 404 with the shared error envelope, no artifact metadata."""
    run_id = make_run(run_id="run_depth_ws", doc_id="doc_depth_ws")

    resp = app_client.get(
        f"/api/v1/runs/{run_id}/artifacts", headers={"X-Workspace": "ws_other"}
    )

    assert resp.status_code == 404
    _assert_envelope(resp.json(), code="RUN_NOT_FOUND", message="run_not_found")


def test_artifacts_same_workspace_lists_seeded_items(app_client, make_run):
    """Owner workspace sees its run's artifact rows (shape-checked)."""
    from opendoc_ai.db import get_session
    from opendoc_ai.db.repository import add_artifact

    run_id = make_run(run_id="run_depth_ok", doc_id="doc_depth_ok")
    with get_session() as session:
        add_artifact(
            session,
            run_id=run_id,
            artifact_type="manifest",
            object_key=f"runs/{run_id}/manifest",
            mime_type="application/json",
            size_bytes=10,
        )

    resp = app_client.get(f"/api/v1/runs/{run_id}/artifacts")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert set(items[0]) == {"artifact_type", "object_key", "mime_type", "size_bytes"}
    assert items[0]["artifact_type"] == "manifest"
    assert items[0]["object_key"] == f"runs/{run_id}/manifest"
    assert items[0]["mime_type"] == "application/json"
    assert items[0]["size_bytes"] == 10


def test_result_unknown_run_envelope(app_client):
    resp = app_client.get("/api/v1/runs/run_missing_depth/result")
    assert resp.status_code == 404
    _assert_envelope(resp.json(), code="RUN_NOT_FOUND", message="run_not_found")


def test_result_not_ready_409_envelope(app_client, make_run):
    """Queued run without a result key -> 409 RESULT_NOT_READY envelope."""
    run_id = make_run(run_id="run_depth_queued", doc_id="doc_depth_queued", status="queued")

    resp = app_client.get(f"/api/v1/runs/{run_id}/result")
    assert resp.status_code == 409
    body = resp.json()
    _assert_envelope(body, code="RESULT_NOT_READY")
    assert body["message"].startswith("result_not_ready")


# ---------------------------------------------------------------------------
# Authz on the artifacts endpoint (API)
# ---------------------------------------------------------------------------


def _enable_auth(monkeypatch, keys: str) -> None:
    monkeypatch.setenv("OPENDOC_API_KEY", "main-key")
    monkeypatch.setenv("OPENDOC_API_KEYS", keys)


def test_artifacts_missing_api_key_401_envelope(app_client, make_run, monkeypatch):
    run_id = make_run(run_id="run_depth_ak", doc_id="doc_depth_ak")
    _enable_auth(monkeypatch, "owner-key:default:owner")

    resp = app_client.get(f"/api/v1/runs/{run_id}/artifacts")
    assert resp.status_code == 401
    _assert_envelope(resp.json(), code="UNAUTHORIZED")


def test_artifacts_invalid_api_key_401_envelope(app_client, make_run, monkeypatch):
    run_id = make_run(run_id="run_depth_ik", doc_id="doc_depth_ik")
    _enable_auth(monkeypatch, "owner-key:default:owner")

    resp = app_client.get(
        f"/api/v1/runs/{run_id}/artifacts", headers={"X-API-Key": "wrong-key"}
    )
    assert resp.status_code == 401
    body = resp.json()
    _assert_envelope(body, code="UNAUTHORIZED")
    assert body["message"] == "invalid_api_key"


def test_artifacts_viewer_key_can_list(app_client, make_run, monkeypatch):
    """Viewer holds ``documents:read``, which is the action this endpoint
    requires — listing metadata is allowed for viewers."""
    run_id = make_run(run_id="run_depth_vw", doc_id="doc_depth_vw")
    _enable_auth(monkeypatch, "viewer-key:default:viewer")

    resp = app_client.get(
        f"/api/v1/runs/{run_id}/artifacts", headers={"X-API-Key": "viewer-key"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


def test_artifacts_cross_tenant_key_404_ignores_workspace_header(
    app_client, make_run, monkeypatch
):
    """With auth on, workspace comes from the key registry — a spoofed
    ``X-Workspace: default`` header must not expose another tenant's run."""
    run_id = make_run(run_id="run_depth_ct", doc_id="doc_depth_ct")
    _enable_auth(monkeypatch, "other-key:ws_other:owner")

    resp = app_client.get(
        f"/api/v1/runs/{run_id}/artifacts",
        headers={"X-API-Key": "other-key", "X-Workspace": "default"},
    )
    assert resp.status_code == 404
    _assert_envelope(resp.json(), code="RUN_NOT_FOUND", message="run_not_found")


def test_artifacts_request_id_echoed_in_error(app_client, monkeypatch):
    """Custom ``X-Request-ID`` is echoed verbatim in the error envelope."""
    custom_rid = "req_pipeline_llm_depth_42"
    resp = app_client.get(
        "/api/v1/runs/run_no_such_artifacts/artifacts",
        headers={"X-Request-ID": custom_rid},
    )
    assert resp.status_code == 404
    body = resp.json()
    _assert_envelope(body, code="RUN_NOT_FOUND")
    assert body["request_id"] == custom_rid
