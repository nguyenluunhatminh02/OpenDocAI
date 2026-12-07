"""Depth tests for :mod:`opendoc_ai.extraction.llm_client`.

Complements ``tests/test_llm_client.py`` with edge cases the first pass
missed: empty inputs, unicode / Vietnamese payloads, per-client credential
isolation, Authorization handling, the feature-flag-off path, and the
structured shape of :class:`LlmError` / its subclasses.

Everything runs offline against ``httpx.MockTransport``; the default suite
keeps ``OPENDOC_LLM_PROVIDER`` unset so no network is ever opened.
"""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from opendoc_ai.extraction.llm_client import (
    LlmClient,
    LlmConfigError,
    LlmError,
    LlmTimeoutError,
    extract_json_block,
    strip_markdown_fences,
)

API_KEY = "sk-depth-secret-do-not-leak"
BASE_URL = "https://llm.depth.test/v1"

# Marker embedded in prompts / evidence so we can prove it is never logged.
DOC_MARKER = "Tài liệu mật: số hợp đồng 123/AB"


def _client(handler, base_url: str = BASE_URL, api_key: str = API_KEY, **kwargs) -> LlmClient:
    return LlmClient(
        base_url=base_url,
        api_key=api_key,
        model="depth-model",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def _ok(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


class TestEmptyInputs:
    """Empty / blank inputs through chat_json and the JSON helpers."""

    def test_empty_system_and_user_still_sends_payload(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["payload"] = json.loads(request.content)
            return _ok('{"ok": true}')

        client = _client(handler)
        try:
            assert client.chat_json("", "") == {"ok": True}
        finally:
            client.close()

        messages = seen["payload"]["messages"]
        assert messages[0]["content"] == ""
        assert messages[1]["content"] == ""

    def test_empty_schema_hint_does_not_append_schema_section(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["payload"] = json.loads(request.content)
            return _ok('{"ok": true}')

        client = _client(handler)
        try:
            client.chat_json("system only", "user only", schema_hint="")
        finally:
            client.close()

        system_content = seen["payload"]["messages"][0]["content"]
        assert system_content == "system only"
        assert "Schema hint" not in system_content

    def test_empty_json_object_response_is_accepted(self) -> None:
        client = _client(lambda request: _ok("{}"))
        try:
            assert client.chat_json("s", "u") == {}
        finally:
            client.close()

    def test_whitespace_wrapped_object_response(self) -> None:
        client = _client(lambda request: _ok('  \n {"a": 1} \n  '))
        try:
            assert client.chat_json("s", "u") == {"a": 1}
        finally:
            client.close()

    def test_empty_content_string_raises_llm_error(self) -> None:
        client = _client(lambda request: _ok(""))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        assert "not valid JSON" in str(excinfo.value)
        assert API_KEY not in str(excinfo.value)

    def test_whitespace_only_content_raises_llm_error(self) -> None:
        client = _client(lambda request: _ok("   \n\t "))
        try:
            with pytest.raises(LlmError, match="not valid JSON"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_empty_ok_object_with_null_content_raises(self) -> None:
        client = _client(
            lambda request: httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": None}}]},
            )
        )
        try:
            with pytest.raises(LlmError, match="content is null"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_missing_content_key_raises(self) -> None:
        client = _client(
            lambda request: httpx.Response(
                200, json={"choices": [{"message": {"role": "assistant"}}]}
            )
        )
        try:
            with pytest.raises(LlmError, match="missing choices"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_choices_null_raises_missing_choices(self) -> None:
        client = _client(
            lambda request: httpx.Response(200, json={"choices": None})
        )
        try:
            with pytest.raises(LlmError, match="missing choices"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_envelope_is_bare_list_raises_missing_choices(self) -> None:
        client = _client(lambda request: httpx.Response(200, json=[1, 2, 3]))
        try:
            with pytest.raises(LlmError, match="missing choices"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_non_string_content_int_raises_type_error_shape(self) -> None:
        client = _client(
            lambda request: httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": 123}}]},
            )
        )
        try:
            with pytest.raises(LlmError, match=r"not a string \(got int\)"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_non_string_content_list_raises_type_error_shape(self) -> None:
        client = _client(
            lambda request: httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"role": "assistant", "content": ["a", "b"]}}
                    ]
                },
            )
        )
        try:
            with pytest.raises(LlmError, match=r"not a string \(got list\)"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_null_content_is_null_response_body(self) -> None:
        client = _client(lambda request: httpx.Response(200, text=""))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        err = excinfo.value
        assert err.status == 200
        assert "not valid JSON" in str(err)

    def test_extract_json_block_only_whitespace_returns_none(self) -> None:
        assert extract_json_block("   \n\t ") is None

    def test_strip_markdown_fences_empty_string(self) -> None:
        assert strip_markdown_fences("") == ""


class TestUnicodeVietnamese:
    """Vietnamese / unicode content must round-trip and never leak secrets."""

    def test_vietnamese_json_roundtrip(self) -> None:
        payload = {
            "họ_ten": "Nguyễn Văn A",
            "số_tiền": "1.500.000 VNĐ",
            "ghi_chú": "hóa đơn #123",
            "trạng_thái": "đã thanh toán",
        }
        client = _client(
            lambda request: _ok(json.dumps(payload, ensure_ascii=False))
        )
        try:
            assert client.chat_json("s", "u") == payload
        finally:
            client.close()

    def test_unicode_escapes_in_json_content(self) -> None:
        # JSON \u escapes for Vietnamese "a-dot-below" (1ea1) and "e-dot-below" (1ec7).
        raw = '{"text": "\\u1ea1n vi\\u1ec7t"}'
        expected = "\u1ea1" + "n vi" + "\u1ec7" + "t"
        client = _client(lambda request: _ok(raw))
        try:
            assert client.chat_json("s", "u") == {"text": expected}
        finally:
            client.close()

    def test_vietnamese_prompts_sent_intact(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["payload"] = json.loads(request.content)
            return _ok('{"ok": true}')

        system = "Bạn là trợ lý trích xuất hóa đơn."
        user = f"Câu hỏi: tổng tiền là bao nhiêu? {DOC_MARKER}"
        client = _client(handler)
        try:
            client.chat_json(system, user)
        finally:
            client.close()

        messages = seen["payload"]["messages"]
        assert messages[0]["content"].startswith(system)
        assert messages[1]["content"] == user
        assert DOC_MARKER in messages[1]["content"]

    def test_fence_stripping_with_vietnamese_prose(self) -> None:
        content = (
            "Dưới đây là kết quả:\n"
            '```json\n{"kết_quả": "thành công", "ghi_chú": "OK"}\n'
            "```\nHết."
        )
        client = _client(lambda request: _ok(content))
        try:
            assert client.chat_json("s", "u") == {
                "kết_quả": "thành công",
                "ghi_chú": "OK",
            }
        finally:
            client.close()

    def test_extract_json_block_braces_inside_vietnamese_string(self) -> None:
        text = '{"chú thích": "có { ngoặc } nháy và \\" dấu"}'
        assert extract_json_block(text) == text

    def test_extract_json_block_vietnamese_before_object(self) -> None:
        text = 'Kết quả: {"số_điện_thoại": "0901 234 567"} nhé.'
        assert extract_json_block(text) == '{"số_điện_thoại": "0901 234 567"}'

    def test_strip_markdown_fences_vietnamese_payload(self) -> None:
        fenced = '```json\n{"tiền_tệ": "VNĐ"}\n```'
        assert strip_markdown_fences(fenced) == '{"tiền_tệ": "VNĐ"}'

    def test_error_body_with_unicode_truncates_and_redacts(self) -> None:
        body = (
            f"Lỗi xác thực cho {DOC_MARKER}; "
            f"Authorization: Bearer leaked-unicode-token; "
            f"key={API_KEY}; "
            + "ậ" * 400
        )

        client = _client(lambda request: httpx.Response(401, text=body))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert err.status == 401
        assert API_KEY not in str(err)
        assert "leaked-unicode-token" not in str(err)
        assert err.body is not None
        assert len(err.body) <= 200

    def test_no_logging_of_document_content_or_api_key(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"boom key={API_KEY} {DOC_MARKER}")

        with caplog.at_level(logging.DEBUG):
            client = _client(handler)
            try:
                with pytest.raises(LlmError):
                    client.chat_json(
                        "Hệ thống {DOC}",
                        f"Người dùng hỏi: {DOC_MARKER}",
                    )
            finally:
                client.close()

        joined = "\n".join(
            f"{r.levelname} {r.getMessage()}" for r in caplog.records
        )
        assert API_KEY not in joined
        assert DOC_MARKER not in joined
        assert "Hệ thống" not in joined
        assert "Người dùng hỏi" not in joined


class TestClientIsolationAndAuthz:
    """Per-client credentials must not cross between instances; key stays a header."""

    def test_two_clients_send_only_their_own_credentials(self) -> None:
        seen: dict[str, list[tuple[str, str | None, bytes]]] = {"a": [], "b": []}

        def make_handler(name: str):
            def handler(request: httpx.Request) -> httpx.Response:
                seen[name].append(
                    (
                        str(request.url),
                        request.headers.get("Authorization"),
                        request.content,
                    )
                )
                return _ok('{"ok": true}')

            return handler

        client_a = _client(
            make_handler("a"),
            base_url="https://ws-a.test/v1",
            api_key="key-for-workspace-a",
        )
        client_b = _client(
            make_handler("b"),
            base_url="https://ws-b.test/v1",
            api_key="key-for-workspace-b",
        )
        try:
            client_a.chat_json("s", "u")
            client_b.chat_json("s", "u")
        finally:
            client_a.close()
            client_b.close()

        url_a, auth_a, body_a = seen["a"][0]
        url_b, auth_b, body_b = seen["b"][0]

        assert url_a.startswith("https://ws-a.test/v1/chat/completions")
        assert url_b.startswith("https://ws-b.test/v1/chat/completions")
        assert auth_a == "Bearer key-for-workspace-a"
        assert auth_b == "Bearer key-for-workspace-b"
        # No cross-contamination of keys in URL, headers, or JSON body.
        assert "key-for-workspace-b" not in url_a
        assert "key-for-workspace-b" not in auth_a
        assert b"key-for-workspace-b" not in body_a
        assert "key-for-workspace-a" not in url_b
        assert "key-for-workspace-a" not in auth_b
        assert b"key-for-workspace-a" not in body_b

    def test_api_key_never_appears_in_url_or_payload(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["payload"] = request.content.decode("utf-8")
            seen["auth"] = request.headers.get("Authorization")
            return _ok('{"ok": true}')

        client = _client(handler)
        try:
            client.chat_json("system", "user", schema_hint='{"k": "string"}')
        finally:
            client.close()

        assert seen["auth"] == f"Bearer {API_KEY}"
        assert API_KEY not in seen["url"]
        assert API_KEY not in seen["payload"]
        assert "?" not in seen["url"] or "key" not in seen["url"].lower()

    def test_api_key_with_special_characters_sent_verbatim(self) -> None:
        special = "sk+depth/=key==with.special_chars"
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("Authorization")
            return _ok('{"ok": true}')

        client = _client(handler, api_key=special)
        try:
            client.chat_json("s", "u")
        finally:
            client.close()
        assert seen["auth"] == f"Bearer {special}"

    def test_sequential_calls_on_same_client_keep_same_auth(self) -> None:
        auths: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            auths.append(request.headers.get("Authorization"))
            return _ok('{"n": 1}')

        client = _client(handler)
        try:
            client.chat_json("s", "u")
            client.chat_json("s", "u")
        finally:
            client.close()
        assert auths == [f"Bearer {API_KEY}", f"Bearer {API_KEY}"]

    def test_constructor_rejects_blank_base_url_api_key_model(self) -> None:
        with pytest.raises(LlmConfigError, match="base_url is required"):
            LlmClient(base_url="   ", api_key="k", model="m")
        with pytest.raises(LlmConfigError, match="api_key is required"):
            LlmClient(base_url="https://x.test/v1", api_key="", model="m")
        with pytest.raises(LlmConfigError, match="model is required"):
            LlmClient(base_url="https://x.test/v1", api_key="k", model="  ")

    def test_base_url_trailing_slash_normalized(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return _ok('{"ok": true}')

        client = _client(handler, base_url="https://llm.depth.test/v1/")
        try:
            assert client.base_url == "https://llm.depth.test/v1"
            client.chat_json("s", "u")
        finally:
            client.close()
        assert seen["url"] == "https://llm.depth.test/v1/chat/completions"
        assert "//chat" not in seen["url"].split("://", 1)[-1]


class TestFeatureFlagOffPath:
    """``OPENDOC_LLM_PROVIDER`` unset / blank must fail closed, offline."""

    @staticmethod
    def _no_network_transport() -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError(f"unexpected network call to {request.url}")

        return httpx.MockTransport(handler)

    def test_whitespace_only_provider_raises_config_error(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "   ",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "m",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_PROVIDER"):
            LlmClient.from_env(env, transport=self._no_network_transport())

    def test_whitespace_only_api_key_raises_config_error(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": "   ",
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "m",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_API_KEY"):
            LlmClient.from_env(env, transport=self._no_network_transport())

    def test_whitespace_only_base_url_raises_config_error(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": "  ",
            "OPENDOC_LLM_MODEL": "m",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_BASE_URL"):
            LlmClient.from_env(env, transport=self._no_network_transport())

    def test_whitespace_only_model_raises_config_error(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "\t",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_MODEL"):
            LlmClient.from_env(env, transport=self._no_network_transport())

    def test_from_env_none_uses_os_environ_and_stays_offline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in (
            "OPENDOC_LLM_PROVIDER",
            "OPENDOC_LLM_API_KEY",
            "OPENDOC_LLM_BASE_URL",
            "OPENDOC_LLM_MODEL",
            "OPENDOC_LLM_TIMEOUT_SECONDS",
            "OPENDOC_LLM_MAX_TOKENS",
            "OPENDOC_LLM_TEMPERATURE",
        ):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_PROVIDER"):
            LlmClient.from_env(None, transport=self._no_network_transport())

    def test_config_error_is_llm_error_subclass(self) -> None:
        assert issubclass(LlmConfigError, LlmError)
        with pytest.raises(LlmConfigError) as excinfo:
            LlmClient.from_env({})
        err = excinfo.value
        assert isinstance(err, LlmError)
        assert err.status is None
        assert err.body is None

    def test_missing_optional_numerics_use_defaults(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "m",
        }
        client = LlmClient.from_env(env, transport=self._no_network_transport())
        try:
            assert client.timeout == 30.0
            assert client.max_tokens == 1024
            assert client.temperature == 0.0
        finally:
            client.close()

    def test_blank_optional_numerics_fall_back_to_defaults(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "m",
            "OPENDOC_LLM_TIMEOUT_SECONDS": "",
            "OPENDOC_LLM_MAX_TOKENS": "",
            "OPENDOC_LLM_TEMPERATURE": "",
        }
        client = LlmClient.from_env(env, transport=self._no_network_transport())
        try:
            assert client.timeout == 30.0
            assert client.max_tokens == 1024
            assert client.temperature == 0.0
        finally:
            client.close()

    def test_from_env_failure_builds_no_usable_client(self) -> None:
        """Config failure surfaces before any request machinery is exercised."""
        with pytest.raises(LlmConfigError):
            LlmClient.from_env({}, transport=self._no_network_transport())
        # A second, valid build still works offline via MockTransport.
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "m",
        }
        client = LlmClient.from_env(
            env, transport=httpx.MockTransport(lambda r: _ok('{"ok": true}'))
        )
        try:
            assert client.chat_json("s", "u") == {"ok": True}
        finally:
            client.close()


class TestErrorEnvelopeShape:
    """``LlmError`` carries a stable ``status`` / ``body`` envelope."""

    def test_bare_llm_error_defaults(self) -> None:
        err = LlmError("boom")
        assert err.status is None
        assert err.body is None
        assert str(err) == "boom"

    def test_timeout_error_envelope(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow")

        client = _client(handler, timeout=0.5)
        try:
            with pytest.raises(LlmTimeoutError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert isinstance(err, LlmError)
        assert err.status is None
        assert err.body is None
        assert "timed out" in str(err)

    def test_connect_error_envelope_has_no_status_or_body(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        client = _client(handler)
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert err.status is None
        assert err.body is None
        assert "LLM request failed" in str(err)

    def test_http_error_envelope_fields(self) -> None:
        raw = f'{{"error": "rate limited; key={API_KEY}"}}'

        client = _client(lambda request: httpx.Response(429, text=raw))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert err.status == 429
        assert err.body is not None
        assert isinstance(err.body, str)
        assert len(err.body) <= 200
        assert "429" in str(err)
        assert "LLM request failed with status 429" in str(err)
        assert API_KEY not in str(err)
        assert API_KEY not in (err.body or "")

    def test_redirect_status_is_treated_as_error(self) -> None:
        client = _client(
            lambda request: httpx.Response(302, headers={"Location": "/elsewhere"})
        )
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        err = excinfo.value
        assert err.status == 302
        assert "status 302" in str(err)

    def test_non_2xx_json_body_still_redacts_key(self) -> None:
        body = json.dumps(
            {"message": "invalid api key provided", "key": API_KEY}
        )
        client = _client(lambda request: httpx.Response(401, text=body))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        err = excinfo.value
        assert err.status == 401
        assert API_KEY not in str(err)
        assert API_KEY not in (err.body or "")

    def test_invalid_json_envelope_has_status_200_and_body(self) -> None:
        client = _client(
            lambda request: httpx.Response(200, text="<html>oops</html>")
        )
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert err.status == 200
        assert err.body is not None
        assert "not valid JSON" in str(err)
        assert API_KEY not in str(err)

    def test_parse_failure_body_snippet_is_sanitized(self) -> None:
        content = f"not json but mentions key={API_KEY}"
        client = _client(lambda request: _ok(content))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert err.status is None
        assert err.body is not None
        assert API_KEY not in err.body
        assert API_KEY not in str(err)
        assert len(err.body) <= 200

    def test_non_object_json_error_names_got_type(self) -> None:
        client = _client(lambda request: _ok("true"))
        try:
            with pytest.raises(LlmError, match=r"must be an object, got bool"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_fenced_array_is_rejected_as_non_object(self) -> None:
        client = _client(lambda request: _ok('```json\n[1, 2]\n```'))
        try:
            with pytest.raises(LlmError, match=r"must be an object, got list"):
                client.chat_json("s", "u")
        finally:
            client.close()


class TestContextManagerAndReuse:
    def test_context_manager_closes_and_returns_result(self) -> None:
        with _client(lambda request: _ok('{"via": "ctx"}')) as client:
            assert client.chat_json("s", "u") == {"via": "ctx"}

    def test_double_close_is_safe_and_closed_client_fails_clearly(self) -> None:
        client = _client(lambda request: _ok('{"ok": 1}'))
        client.close()
        client.close()  # idempotent
        with pytest.raises(RuntimeError, match="closed"):
            client.chat_json("s", "u")
        # A replacement client built independently still works offline.
        fresh = _client(lambda request: _ok('{"ok": 2}'))
        try:
            assert fresh.chat_json("s", "u") == {"ok": 2}
        finally:
            fresh.close()


class TestExtractJsonBlockDepth:
    def test_array_of_objects(self) -> None:
        text = '[{"a": 1}, {"b": 2}]'
        assert extract_json_block(text) == text

    def test_square_bracket_opener_wins_over_later_object(self) -> None:
        text = 'list [1, 2] then {"a": 1}'
        assert extract_json_block(text) == "[1, 2]"

    def test_closing_brace_without_opener_before_object(self) -> None:
        # Leading stray closer is skipped; scan starts at the first opener.
        text = '}{"a": 1}'
        assert extract_json_block(text) == '{"a": 1}'

    def test_stray_closer_only_returns_none(self) -> None:
        assert extract_json_block("}") is None
        assert extract_json_block("]") is None

    def test_object_with_trailing_garbage_returns_object(self) -> None:
        assert extract_json_block('{"a": 1} trailing') == '{"a": 1}'

    def test_escaped_backslash_before_quote_in_string(self) -> None:
        # \" inside a string: the backslash escapes the quote, string continues.
        text = '{"a": "val\\\\", "b": 2}'
        assert extract_json_block(text) == text

    def test_strip_fence_language_tag_variants(self) -> None:
        assert strip_markdown_fences('```JSON\n{"a":1}\n```') == '{"a":1}'
        assert strip_markdown_fences('```python\n{"a":1}\n```') == '{"a":1}'
        assert strip_markdown_fences('```   \n{"a":1}\n```') == '{"a":1}'
