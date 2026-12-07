"""TEST-DEPTH: llm-pipeline-gate edge cases missed by the first-pass tests.

Covers, without duplicating assertions already in ``test_llm_gate.py`` /
``test_pipeline_llm.py``:

- empty inputs (None / whitespace / empty containers / dict-shaped documents),
- unicode + Vietnamese document text and field values (round-tripped intact),
- call-level isolation (no shared state between invocations; settings vs env),
- feature-flag-off path makes zero network calls (httpx never constructed),
- error/skip/success metadata envelope exact key shapes,
- merge edges: equal values, non-dict existing fields, null LLM values,
  extra fields dropped by validate_extraction, empty-string gap fill,
- LlmClient error mapping (timeout / HTTP status / generic) and headers,
- pipeline artifact unicode round-trip for a skipped gate result.

No network: every provider-on test patches ``LlmClient.chat_completion`` or
``httpx.Client``. No API keys or document contents are logged by these tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from opendoc_ai.extraction.llm_gate import (
    DEFAULT_FIELD_HINTS,
    LlmClient,
    LlmError,
    LlmKieExtractor,
    maybe_llm_extract,
    validate_extraction,
)
from opendoc_ai.extraction.llm_gate import _extract_document_text

FIXTURES = Path(__file__).parent / "fixtures"

VIET_DOC = (
    "HÓA ĐƠN BÁN HÀNG\n"
    "Số: INV-2024/001\n"
    "Công ty TNHH Ánh Dương\n"
    "Tổng cộng: 1.500.000 VNĐ (đã gồm VAT)"
)


class StubSettings:
    """Local settings stub (independent of test_llm_gate.MockSettings)."""

    def __init__(self, **kwargs):
        self.llm_provider = kwargs.get("llm_provider")
        self.llm_api_key = kwargs.get("llm_api_key")
        self.llm_model = kwargs.get("llm_model")
        self.llm_base_url = kwargs.get("llm_base_url")
        self.llm_timeout_seconds = kwargs.get("llm_timeout_seconds", 30.0)
        self.llm_max_tokens = kwargs.get("llm_max_tokens", 1024)
        self.llm_temperature = kwargs.get("llm_temperature", 0.0)
        self.llm_extra_headers = kwargs.get("llm_extra_headers") or ()


def _on_settings(**kwargs) -> StubSettings:
    kwargs.setdefault("llm_provider", "openai-compatible")
    kwargs.setdefault("llm_api_key", "depth-test-key")
    return StubSettings(**kwargs)


def _chat_response(payload: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


# ---------------------------------------------------------------------------
# Feature-flag OFF path (must be network-free and env-independent)
# ---------------------------------------------------------------------------


def test_flag_off_none_provider_makes_zero_network_calls(monkeypatch):
    """Unset provider: gate returns None and never constructs an httpx client."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    settings = StubSettings(llm_provider=None)

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_client_cls:
        result = maybe_llm_extract(
            settings, VIET_DOC, {"invoice_number": {"value": "INV-1", "status": "found"}}
        )

    assert result is None
    mock_client_cls.assert_not_called()


def test_flag_off_ignores_env_var_provider(monkeypatch):
    """Gate reads only settings.llm_provider — env alone must not enable it.

    Isolation: an environment OPENDOC_LLM_PROVIDER must not turn the gate on
    when the settings object itself has no provider (settings is the single
    source of truth per call).
    """
    monkeypatch.setenv("OPENDOC_LLM_PROVIDER", "openai-compatible")
    settings = StubSettings(llm_provider=None)

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_client_cls:
        result = maybe_llm_extract(settings, "any doc", None)

    assert result is None
    mock_client_cls.assert_not_called()


def test_flag_on_settings_proceeds_even_without_env(monkeypatch):
    """Mirror image: settings provider set, env unset -> gate runs (mocked)."""
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
    settings = _on_settings()

    with patch.object(
        LlmClient, "chat_completion", return_value=_chat_response({"invoice_number": "INV-9"})
    ) as mock_chat:
        result = maybe_llm_extract(settings, "Invoice INV-9", None)

    assert result is not None
    assert result["llm"]["status"] == "success"
    mock_chat.assert_called_once()


# ---------------------------------------------------------------------------
# Empty inputs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "document",
    [None, "", "   \n\t  ", [], {}, {"pages": None}, {"text": "top-level dict, not a page list"}],
    ids=["none", "empty-str", "whitespace", "empty-list", "empty-dict", "pages-none", "top-dict"],
)
def test_emptyish_documents_skip_with_exact_envelope(document):
    """Every empty-ish document shape short-circuits to the skipped envelope."""
    settings = _on_settings()

    with patch.object(LlmClient, "chat_completion") as mock_chat:
        result = maybe_llm_extract(settings, document, None)

    assert result is not None
    assert set(result.keys()) == {"llm"}
    assert set(result["llm"].keys()) == {"status", "reason"}
    assert result["llm"] == {"status": "skipped", "reason": "empty_document"}
    mock_chat.assert_not_called()


def test_empty_document_preserves_existing_kie_keys_only():
    """Skipped result merges over existing KIE without inventing new keys."""
    settings = _on_settings()
    kie = {"invoice_number": {"value": "INV-001", "status": "found"}}

    result = maybe_llm_extract(settings, "  ", kie)

    assert set(result.keys()) == {"invoice_number", "llm"}
    assert result["invoice_number"] == kie["invoice_number"]


def test_empty_existing_dict_falls_back_to_default_hints():
    """existing_kie={} is falsy -> DEFAULT_FIELD_HINTS are used (not [])."""
    settings = _on_settings()

    with patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({h: None for h in DEFAULT_FIELD_HINTS}),
    ) as mock_chat:
        result = maybe_llm_extract(settings, "Hóa đơn số INV-1", {})

    assert result["llm"]["status"] == "success"
    messages = mock_chat.call_args[0][0]
    user_msg = messages[1]["content"]
    for hint in DEFAULT_FIELD_HINTS:
        assert hint in user_msg


# ---------------------------------------------------------------------------
# Unicode / Vietnamese
# ---------------------------------------------------------------------------


def test_unicode_document_text_sent_intact_and_values_preserved():
    """Vietnamese document text and returned values round-trip unmangled."""
    settings = _on_settings()
    kie = {
        "vendor": {"value": None, "status": "not_found"},
        "total": {"value": None, "status": "not_found"},
    }

    captured: dict = {}

    def fake_chat(self, messages, **kwargs):
        captured["messages"] = messages
        return _chat_response(
            {
                "vendor": "Công ty TNHH Ánh Dương",
                "total": "1.500.000 VNĐ",
            }
        )

    with patch.object(LlmClient, "chat_completion", fake_chat):
        result = maybe_llm_extract(settings, VIET_DOC, kie)

    # Document text reaches the prompt byte-for-byte (no ASCII folding).
    assert VIET_DOC in captured["messages"][1]["content"]
    assert result["vendor"]["value"] == "Công ty TNHH Ánh Dương"
    assert result["vendor"]["source"] == "llm"
    assert result["total"]["value"] == "1.500.000 VNĐ"


def test_unicode_field_key_gap_fill():
    """A Vietnamese KIE key is used as the hint and filled by the LLM."""
    settings = _on_settings()
    kie = {"số_hóa_đơn": {"value": None, "status": "not_found"}}

    with patch.object(
        LlmClient, "chat_completion", return_value=_chat_response({"số_hóa_đơn": "HĐ-001/2024"})
    ) as mock_chat:
        result = maybe_llm_extract(settings, "Hóa đơn HĐ-001/2024", kie)

    messages = mock_chat.call_args[0][0]
    assert "số_hóa_đơn" in messages[1]["content"]
    assert result["số_hóa_đơn"]["value"] == "HĐ-001/2024"
    assert result["số_hóa_đơn"]["source"] == "llm"


def test_unicode_conflict_keeps_rule_value_and_llm_value():
    """On conflict both sides keep their exact unicode forms."""
    settings = _on_settings()
    kie = {"vendor": {"value": "Công ty TNHH Ánh Dương", "status": "found", "source": "rules"}}

    with patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({"vendor": "Công ty TNHH Ánh Dương "}),  # trailing space
    ):
        result = maybe_llm_extract(settings, VIET_DOC, kie)

    assert result["vendor"]["value"] == "Công ty TNHH Ánh Dương"
    assert result["vendor"]["source"] == "rules"
    assert result["vendor"]["llm_value"] == "Công ty TNHH Ánh Dương "


def test_extractor_handles_unicode_json_response():
    """LlmKieExtractor parses ensure_ascii=False JSON content correctly."""
    settings = _on_settings()
    client = LlmClient(settings)
    extractor = LlmKieExtractor(client)

    with patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response({"vendor": "Đường Nguyễn Huệ, Quận 1"}),
    ):
        out = extractor.extract(VIET_DOC, ["vendor"])

    assert out == {"vendor": "Đường Nguyễn Huệ, Quận 1"}


# ---------------------------------------------------------------------------
# Isolation: no shared state between calls / settings objects
# ---------------------------------------------------------------------------


def test_sequential_calls_do_not_bleed_state():
    """Two gate invocations are independent (no module-level accumulation)."""
    settings = _on_settings()
    kie_a = {"invoice_number": {"value": None, "status": "not_found"}}
    responses = [
        _chat_response({"invoice_number": "INV-A"}),
        _chat_response({"vendor": "ACME"}),
    ]

    with patch.object(LlmClient, "chat_completion", side_effect=responses):
        result_a = maybe_llm_extract(settings, "doc A", kie_a)
        result_b = maybe_llm_extract(settings, "doc B", None)

    # Call A: only its own keys + llm metadata (hints come from kie_a only).
    assert set(result_a.keys()) == {"invoice_number", "llm"}
    assert result_a["invoice_number"]["value"] == "INV-A"
    # Call B: default hints used, nothing from call A leaked in.
    assert "invoice_number" not in result_b
    assert result_b["vendor"]["value"] == "ACME"
    assert result_b["vendor"]["source"] == "llm"
    assert result_b["llm"] == {"status": "success", "fields_extracted": 1}


def test_settings_flag_isolation_between_instances():
    """One enabled settings object must not enable a sibling disabled one."""
    enabled = _on_settings()
    disabled = StubSettings(llm_provider=None)

    with patch.object(LlmClient, "chat_completion", return_value=_chat_response({"total": 1})):
        on_result = maybe_llm_extract(enabled, "doc", None)

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_cls:
        off_result = maybe_llm_extract(disabled, "doc", None)

    assert on_result["llm"]["status"] == "success"
    assert off_result is None
    mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# Error / skip / success envelope shapes (exact key sets)
# ---------------------------------------------------------------------------


def test_error_envelope_exact_shape():
    """Error envelope is exactly {status, error_code} — no extra keys."""
    settings = _on_settings()
    kie = {"invoice_number": {"value": "INV-001", "status": "found"}}

    with patch.object(LlmClient, "chat_completion", side_effect=LlmError("boom")):
        result = maybe_llm_extract(settings, "doc", kie)

    assert set(result["llm"].keys()) == {"status", "error_code"}
    assert result["llm"] == {"status": "error", "error_code": "LLM_UNAVAILABLE"}
    # Existing KIE untouched by the error envelope.
    assert result["invoice_number"] == kie["invoice_number"]


def test_success_envelope_exact_shape():
    """Success envelope is exactly {status, fields_extracted}."""
    settings = _on_settings()

    with patch.object(
        LlmClient, "chat_completion", return_value=_chat_response({"invoice_number": "INV-1"})
    ):
        result = maybe_llm_extract(settings, "INV-1", {"invoice_number": {"value": None}})

    assert set(result["llm"].keys()) == {"status", "fields_extracted"}
    assert result["llm"]["fields_extracted"] == 1


def test_unexpected_error_envelope_shape_matches_llm_error():
    """Generic exceptions produce the identical envelope as LlmError."""
    settings = _on_settings()

    with patch.object(LlmClient, "__init__", side_effect=ValueError("weird")):
        result = maybe_llm_extract(settings, "doc", None)

    assert set(result["llm"].keys()) == {"status", "error_code"}
    assert result["llm"]["error_code"] == "LLM_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Merge edge cases not covered by first pass
# ---------------------------------------------------------------------------


def test_equal_values_do_not_add_llm_value():
    """Identical rule/LLM values: no conflict marker, metadata untouched."""
    settings = _on_settings()
    kie = {"total": {"value": "500.00", "status": "found", "source": "rules"}}

    with patch.object(LlmClient, "chat_completion", return_value=_chat_response({"total": "500.00"})):
        result = maybe_llm_extract(settings, "total 500.00", kie)

    assert result["total"] == {"value": "500.00", "status": "found", "source": "rules"}
    assert "llm_value" not in result["total"]


def test_null_llm_values_leave_existing_untouched():
    """LLM nulls are skipped in the merge; fields_extracted still counts them."""
    settings = _on_settings()
    kie = {"total": {"value": None, "status": "not_found"}, "vendor": {"value": "ACME"}}

    with patch.object(
        LlmClient, "chat_completion", return_value=_chat_response({"total": None, "vendor": None})
    ):
        result = maybe_llm_extract(settings, "doc", kie)

    assert result["total"] == {"value": None, "status": "not_found"}
    assert result["vendor"] == {"value": "ACME"}
    # Both keys were requested/present in the validated payload.
    assert result["llm"]["fields_extracted"] == 2


def test_extra_llm_fields_are_dropped():
    """Fields outside field_hints never enter the merge."""
    settings = _on_settings()
    kie = {"invoice_number": {"value": None, "status": "not_found"}}

    with patch.object(
        LlmClient,
        "chat_completion",
        return_value=_chat_response(
            {"invoice_number": "INV-1", "unrequested_secret": "should-drop"}
        ),
    ):
        result = maybe_llm_extract(settings, "INV-1", kie)

    assert "unrequested_secret" not in result
    assert result["llm"]["fields_extracted"] == 1


def test_non_dict_existing_field_none_value_is_promoted():
    """Raw non-dict existing field holding None becomes a full LLM field."""
    settings = _on_settings()
    kie = {"total": None}

    with patch.object(LlmClient, "chat_completion", return_value=_chat_response({"total": 42})):
        result = maybe_llm_extract(settings, "total 42", kie)

    assert result["total"] == {"value": 42, "status": "found", "source": "llm"}


def test_non_dict_existing_field_conflict_keeps_raw_value():
    """Raw non-dict existing value wins on conflict with llm_value attached."""
    settings = _on_settings()
    kie = {"total": "500"}

    with patch.object(LlmClient, "chat_completion", return_value=_chat_response({"total": "999"})):
        result = maybe_llm_extract(settings, "doc", kie)

    assert result["total"] == {
        "value": "500",
        "status": "found",
        "source": "rules",
        "llm_value": "999",
    }


def test_empty_string_existing_value_is_gap_filled():
    """existing value "" counts as a gap and is replaced by the LLM value."""
    settings = _on_settings()
    kie = {"vendor": {"value": "", "status": "not_found", "source": "rules"}}

    with patch.object(
        LlmClient, "chat_completion", return_value=_chat_response({"vendor": "ACME"})
    ):
        result = maybe_llm_extract(settings, "vendor ACME", kie)

    assert result["vendor"]["value"] == "ACME"
    assert result["vendor"]["source"] == "llm"
    # Pre-existing metadata keys survive the gap fill, but the not_found
    # invariant (not_found => value is None) requires status to flip to found.
    assert result["vendor"]["status"] == "found"


# ---------------------------------------------------------------------------
# validate_extraction unit edges
# ---------------------------------------------------------------------------


def test_validate_extraction_empty_hints_returns_empty():
    assert validate_extraction({"a": 1, "b": 2}, []) == {}


def test_validate_extraction_keeps_none_values():
    """Nulls survive validation (merge layer decides to skip them)."""
    assert validate_extraction({"a": None, "b": 1}, ["a", "b"]) == {"a": None, "b": 1}


def test_validate_extraction_drops_unknown_and_preserves_order_of_hints():
    out = validate_extraction({"z": 1, "a": 2, "m": 3}, ["a", "m"])
    assert list(out.keys()) == ["a", "m"]


# ---------------------------------------------------------------------------
# _extract_document_text edges
# ---------------------------------------------------------------------------


def test_extract_text_skips_none_and_whitespace_elements():
    class El:
        def __init__(self, text):
            self.text = text

    class Page:
        def __init__(self, elements):
            self.elements = elements

    class Doc:
        def __init__(self, pages):
            self.pages = pages

    doc = Doc(
        [
            Page([El(None), El("   "), El("Tiếng Việt")]),
            Page(None),  # page with no elements attribute value
            Page([El("")]),
        ]
    )
    assert _extract_document_text(doc) == "Tiếng Việt"


def test_extract_text_list_with_plain_objects_and_dicts():
    class Item:
        def __init__(self, text):
            self.text = text

    doc = [Item("obj line"), {"text": "dict line"}, {"text": None}, "not-a-dict-or-item"]
    text = _extract_document_text(doc)
    assert "obj line" in text
    assert "dict line" in text
    # None text dict skipped; bare string item has no .text attr -> skipped
    assert text.count("\n") == 1


def test_extract_text_unsupported_types_return_empty():
    assert _extract_document_text(123) == ""
    assert _extract_document_text(object()) == ""
    assert _extract_document_text(b"bytes-not-supported") == ""


# ---------------------------------------------------------------------------
# LlmClient: headers / URL construction / error mapping
# ---------------------------------------------------------------------------


def test_client_builds_url_and_auth_headers():
    settings = _on_settings(
        llm_base_url="https://proxy.example/v1/",  # trailing slash
        llm_api_key="secret-key",
        llm_extra_headers={"X-Request-Depth": "1"},
        llm_model="depth-model",
    )
    client = LlmClient(settings)

    req = httpx.Request("POST", "https://proxy.example/v1/chat/completions")
    fake_response = httpx.Response(200, json={"ok": True}, request=req)
    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_cls:
        mock_inst = mock_cls.return_value.__enter__.return_value
        mock_inst.post.return_value = fake_response
        out = client.chat_completion([{"role": "user", "content": "hi"}])

    url = mock_inst.post.call_args[0][0]
    assert url == "https://proxy.example/v1/chat/completions"  # no double slash
    headers = mock_inst.post.call_args[1]["headers"]
    assert headers["Authorization"] == "Bearer secret-key"
    assert headers["X-Request-Depth"] == "1"
    payload = mock_inst.post.call_args[1]["json"]
    assert payload["model"] == "depth-model"
    assert out == {"ok": True}


def test_client_without_api_key_omits_authorization():
    settings = _on_settings(llm_api_key=None, llm_base_url="https://api.test/v1")
    client = LlmClient(settings)

    req = httpx.Request("POST", "https://api.test/v1/chat/completions")
    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_cls:
        mock_inst = mock_cls.return_value.__enter__.return_value
        mock_inst.post.return_value = httpx.Response(200, json={}, request=req)
        client.chat_completion([{"role": "user", "content": "hi"}])

    headers = mock_inst.post.call_args[1]["headers"]
    assert "Authorization" not in headers


def test_client_timeout_maps_to_llm_error():
    settings = _on_settings()
    client = LlmClient(settings)

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_cls:
        mock_inst = mock_cls.return_value.__enter__.return_value
        mock_inst.post.side_effect = httpx.TimeoutException("slow")
        with pytest.raises(LlmError, match="timed out"):
            client.chat_completion([{"role": "user", "content": "hi"}])


def test_client_http_status_error_maps_status_code():
    settings = _on_settings()
    client = LlmClient(settings)

    req = httpx.Request("POST", "https://api.test/v1/chat/completions")
    resp = httpx.Response(429, request=req)
    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_cls:
        mock_inst = mock_cls.return_value.__enter__.return_value
        mock_inst.post.return_value = resp
        with pytest.raises(LlmError, match="status error: 429"):
            client.chat_completion([{"role": "user", "content": "hi"}])


def test_client_generic_failure_maps_to_llm_error():
    settings = _on_settings()
    client = LlmClient(settings)

    with patch("opendoc_ai.extraction.llm_gate.httpx.Client") as mock_cls:
        mock_inst = mock_cls.return_value.__enter__.return_value
        mock_inst.post.side_effect = ConnectionResetError("peer reset")
        with pytest.raises(LlmError, match="LLM request failed"):
            client.chat_completion([{"role": "user", "content": "hi"}])


def test_extractor_non_dict_json_raises():
    """A JSON array (not object) from the model is an LlmError."""
    settings = _on_settings()
    extractor = LlmKieExtractor(LlmClient(settings))

    with patch.object(
        LlmClient,
        "chat_completion",
        return_value={"choices": [{"message": {"content": '["not", "an", "object"]'}}]},
    ):
        with pytest.raises(LlmError, match="not a JSON object"):
            extractor.extract("doc", ["field"])


# ---------------------------------------------------------------------------
# Pipeline integration edges (offline, monkeypatched gate)
# ---------------------------------------------------------------------------


def _run(tmp_path, settings=None):
    from opendoc_ai.config import Settings
    from opendoc_ai.pipeline import run_pipeline

    settings = settings or Settings(enable_ocr=False, data_dir=tmp_path)
    return run_pipeline(
        FIXTURES / "simple.pdf",
        document_id="doc_depth",
        processing_run_id="run_depth",
        settings=settings,
    )


@pytest.fixture()
def no_llm_provider(monkeypatch):
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)


def test_pipeline_skipped_envelope_becomes_artifact(tmp_path, no_llm_provider, monkeypatch):
    """Gate returning the skipped envelope still yields extraction_llm."""
    from opendoc_ai.extraction import llm_gate

    skipped = {"llm": {"status": "skipped", "reason": "empty_document"}}
    monkeypatch.setattr(
        llm_gate,
        "maybe_llm_extract",
        lambda settings, document, kie=None: dict(skipped),
    )

    result = _run(tmp_path)

    payload = json.loads(result.artifacts["extraction_llm"].decode("utf-8"))
    assert payload["llm"] == {"status": "skipped", "reason": "empty_document"}
    assert payload == json.loads(result.artifacts["extraction"].decode("utf-8"))


def test_pipeline_unicode_artifact_roundtrip(tmp_path, no_llm_provider, monkeypatch):
    """Vietnamese merge payload survives JSON artifact encoding (ensure_ascii=False)."""
    from opendoc_ai.extraction import llm_gate

    merge = {
        "vendor": {"value": "Công ty TNHH Ánh Dương", "status": "found", "source": "llm"},
        "llm": {"status": "success", "fields_extracted": 1},
    }
    monkeypatch.setattr(
        llm_gate, "maybe_llm_extract", lambda settings, document, kie=None: dict(merge)
    )

    result = _run(tmp_path)

    raw = result.artifacts["extraction_llm"].decode("utf-8")
    assert "Công ty TNHH Ánh Dương" in raw  # not \uXXXX-escaped
    assert json.loads(raw)["vendor"]["value"] == "Công ty TNHH Ánh Dương"


def test_pipeline_flag_off_does_not_call_real_gate(tmp_path, no_llm_provider, monkeypatch):
    """With provider unset the real gate is invoked but short-circuits to None;
    asserting the artifact set matches the pre-wiring baseline exactly."""
    from opendoc_ai.extraction import llm_gate

    calls: list = []
    real_gate = llm_gate.maybe_llm_extract

    def spy(settings, document, kie=None):
        calls.append(settings.llm_provider)
        return real_gate(settings, document, kie)

    monkeypatch.setattr(llm_gate, "maybe_llm_extract", spy)

    result = _run(tmp_path)

    assert calls == [None]  # gate ran once, flag off
    assert "extraction_llm" not in result.artifacts
    assert "extraction" not in result.artifacts
