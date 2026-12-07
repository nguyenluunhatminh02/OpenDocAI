"""WIRE-1: LLM extraction gate integration into the pipeline.

Covers:
- maybe_llm_extract returning a merge dict -> ``extraction_llm`` artifact
  present (and folded into ``extraction``),
- maybe_llm_extract raising -> the run still succeeds (LLM never fails a run),
- provider unset (default settings) -> no ``extraction_llm`` artifact key and
  behavior identical to the pre-wiring pipeline.

The LLM path is feature-flagged; these tests monkeypatch the gate so no
network or API key is ever required.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opendoc_ai.config import Settings
from opendoc_ai.pipeline import run_pipeline

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def no_llm_provider(monkeypatch):
    """Ensure OPENDOC_LLM_PROVIDER is unset for the test."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)


def _run(tmp_path, settings: Settings | None = None):
    settings = settings or Settings(enable_ocr=False, data_dir=tmp_path)
    return run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_llm_wire",
        processing_run_id="run_llm_wire",
        settings=settings,
    )


def test_llm_merge_dict_produces_extraction_llm_artifact(tmp_path, no_llm_provider, monkeypatch):
    """Gate returning a merge dict -> extraction_llm artifact is stored."""
    from opendoc_ai.extraction import llm_gate

    merge = {
        "total": {"value": "100", "status": "found", "source": "rules"},
        "vendor": {"value": "ACME", "status": "found", "source": "llm"},
        "llm": {"status": "success", "fields_extracted": 1},
    }
    seen: dict = {}

    def fake_gate(settings, document, kie_result=None):
        seen["called"] = True
        seen["kie"] = kie_result
        return dict(merge)

    monkeypatch.setattr(llm_gate, "maybe_llm_extract", fake_gate)

    result = _run(tmp_path)

    assert seen.get("called") is True
    assert "extraction_llm" in result.artifacts
    payload = json.loads(result.artifacts["extraction_llm"].decode("utf-8"))
    assert payload == merge
    # Merge is folded into the extraction artifact too.
    extraction = json.loads(result.artifacts["extraction"].decode("utf-8"))
    assert extraction == merge
    assert result.document.document.page_count >= 1


def test_llm_gate_raise_does_not_fail_run(tmp_path, no_llm_provider, monkeypatch):
    """Even if the gate raises unexpectedly, the pipeline run succeeds."""
    from opendoc_ai.extraction import llm_gate

    def boom(settings, document, kie_result=None):
        raise RuntimeError("simulated gate explosion")

    monkeypatch.setattr(llm_gate, "maybe_llm_extract", boom)

    result = _run(tmp_path)

    # Run completes with normal artifacts and no llm artifact key.
    assert "canonical_document" in result.artifacts
    assert "manifest" in result.artifacts
    assert "extraction_llm" not in result.artifacts


def test_provider_unset_no_llm_artifact(tmp_path, no_llm_provider):
    """Default settings (no OPENDOC_LLM_PROVIDER): no extraction_llm key."""
    result = _run(tmp_path)

    assert "extraction_llm" not in result.artifacts
    # Behavior identical to before wiring: rule-based KIE off by default.
    assert "extraction" not in result.artifacts
    # Baseline artifacts still present.
    assert "canonical_document" in result.artifacts
    assert "markdown" in result.artifacts
    assert "manifest" in result.artifacts


def test_provider_set_real_gate_no_network_error_status(tmp_path, no_llm_provider, monkeypatch):
    """With a provider configured but a broken endpoint, the gate returns an
    error-status merge (never raises) and the run still succeeds."""
    settings = Settings(
        enable_ocr=False,
        data_dir=tmp_path,
        llm_provider="openai-compatible",
        llm_api_key="test-key",
        llm_base_url="http://127.0.0.1:9/v1",  # unroutable port, no network use in CI
        llm_timeout_seconds=0.1,
    )
    # Point the gate at the real module path but keep it offline-safe by
    # patching LlmClient.chat_completion to raise LlmError.
    from opendoc_ai.extraction import llm_gate

    def fake_chat(self, messages, **kwargs):
        raise llm_gate.LlmError("LLM request failed")

    monkeypatch.setattr(llm_gate.LlmClient, "chat_completion", fake_chat)

    result = _run(tmp_path, settings=settings)

    assert "extraction_llm" in result.artifacts
    payload = json.loads(result.artifacts["extraction_llm"].decode("utf-8"))
    assert payload["llm"]["status"] == "error"
    assert "canonical_document" in result.artifacts
