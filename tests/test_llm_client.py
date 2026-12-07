"""Unit tests for the OpenAI-compatible LLM client (no real network).

All HTTP is mocked with ``httpx.MockTransport``. The feature flag
(``OPENDOC_LLM_PROVIDER`` unset) must keep the default suite offline-safe.
"""

from __future__ import annotations

import json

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

API_KEY = "sk-test-secret-key-do-not-leak"
BASE_URL = "https://llm.test/v1"


def _client(handler, **kwargs) -> LlmClient:
    return LlmClient(
        base_url=BASE_URL,
        api_key=API_KEY,
        model="test-model",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def _ok(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"role": "assistant", "content": content}}
            ]
        },
    )


class TestChatJson:
    def test_success_path_returns_parsed_object(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("Authorization")
            seen["payload"] = json.loads(request.content)
            return _ok('{"total": 42, "currency": "EUR"}')

        client = _client(handler)
        try:
            result = client.chat_json("system", "user", '{"total": "number"}')
        finally:
            client.close()

        assert result == {"total": 42, "currency": "EUR"}
        assert seen["url"] == f"{BASE_URL}/chat/completions"
        assert seen["auth"] == f"Bearer {API_KEY}"
        assert seen["payload"]["model"] == "test-model"
        assert seen["payload"]["messages"][0]["role"] == "system"
        assert seen["payload"]["messages"][1]["content"] == "user"
        # schema hint is folded into the system prompt
        assert "Schema hint" in seen["payload"]["messages"][0]["content"]
        assert seen["payload"]["max_tokens"] == 1024
        assert seen["payload"]["temperature"] == 0.0

    def test_fence_stripping(self) -> None:
        content = '```json\n{"a": 1, "b": [2, 3]}\n```'
        client = _client(lambda request: _ok(content))
        try:
            assert client.chat_json("s", "u") == {"a": 1, "b": [2, 3]}
        finally:
            client.close()

    def test_fence_stripping_with_surrounding_prose(self) -> None:
        content = 'Sure! Here you go:\n```json\n{"ok": true}\n```\nDone.'
        client = _client(lambda request: _ok(content))
        try:
            assert client.chat_json("s", "u") == {"ok": True}
        finally:
            client.close()

    def test_raw_json_without_fences(self) -> None:
        client = _client(lambda request: _ok('{"x": "y"}'))
        try:
            assert client.chat_json("s", "u") == {"x": "y"}
        finally:
            client.close()

    def test_json_embedded_in_prose_via_block_extraction(self) -> None:
        content = 'The answer is {"value": 7} as requested.'
        client = _client(lambda request: _ok(content))
        try:
            assert client.chat_json("s", "u") == {"value": 7}
        finally:
            client.close()

    def test_invalid_json_raises_llm_error(self) -> None:
        client = _client(lambda request: _ok("definitely not json"))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        assert "not valid JSON" in str(excinfo.value)
        assert API_KEY not in str(excinfo.value)

    def test_non_object_json_raises(self) -> None:
        client = _client(lambda request: _ok("[1, 2, 3]"))
        try:
            with pytest.raises(LlmError, match="must be an object"):
                client.chat_json("s", "u")
        finally:
            client.close()

    def test_missing_choices_raises(self) -> None:
        client = _client(
            lambda request: httpx.Response(200, json={"choices": []})
        )
        try:
            with pytest.raises(LlmError, match="choices"):
                client.chat_json("s", "u")
        finally:
            client.close()


class TestErrorRedaction:
    def test_401_redacts_authorization_and_api_key(self) -> None:
        body = (
            "unauthorized; Authorization: Bearer leaked-token-abc; "
            f"key={API_KEY}; "
            + "x" * 500
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text=body)

        client = _client(handler)
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()

        err = excinfo.value
        assert err.status == 401
        message = str(err)
        assert "401" in message
        assert API_KEY not in message
        assert "leaked-token-abc" not in message
        assert "Bearer [REDACTED]" in message or "[REDACTED]" in message
        assert "Bearer leaked-token-abc" not in message
        # body snippet is truncated
        assert err.body is not None
        assert len(err.body) <= 200
        assert len(message) < 400

    def test_500_truncates_body_to_200(self) -> None:
        body = "E" * 1000

        client = _client(lambda request: httpx.Response(500, text=body))
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        err = excinfo.value
        assert err.status == 500
        assert err.body is not None
        assert len(err.body) <= 200
        assert API_KEY not in str(err)

    def test_timeout_raises_llm_timeout_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out")

        client = _client(handler, timeout=0.5)
        try:
            with pytest.raises(LlmTimeoutError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        err = excinfo.value
        assert isinstance(err, LlmError)
        assert "timed out" in str(err)
        assert API_KEY not in str(err)

    def test_connect_error_does_not_leak_key(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(
                f"boom Authorization: Bearer {API_KEY}"
            )

        client = _client(handler)
        try:
            with pytest.raises(LlmError) as excinfo:
                client.chat_json("s", "u")
        finally:
            client.close()
        assert API_KEY not in str(excinfo.value)
        assert "[REDACTED]" in str(excinfo.value)


class TestFeatureFlag:
    def test_from_env_without_provider_raises_config_error(self) -> None:
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_PROVIDER"):
            LlmClient.from_env({})

    def test_from_env_with_provider_but_missing_key(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_BASE_URL": BASE_URL,
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_API_KEY"):
            LlmClient.from_env(env)

    def test_from_env_missing_base_url(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_MODEL": "m",
        }
        with pytest.raises(LlmConfigError, match="OPENDOC_LLM_BASE_URL"):
            LlmClient.from_env(env)

    def test_from_env_happy_path_builds_client_offline(self) -> None:
        env = {
            "OPENDOC_LLM_PROVIDER": "openai-compatible",
            "OPENDOC_LLM_API_KEY": API_KEY,
            "OPENDOC_LLM_BASE_URL": BASE_URL,
            "OPENDOC_LLM_MODEL": "m",
            "OPENDOC_LLM_TIMEOUT_SECONDS": "5",
            "OPENDOC_LLM_MAX_TOKENS": "99",
            "OPENDOC_LLM_TEMPERATURE": "0.2",
        }
        client = LlmClient.from_env(env)
        try:
            assert client.model == "m"
            assert client.timeout == 5.0
            assert client.max_tokens == 99
            assert client.temperature == 0.2
            assert client.base_url == BASE_URL
        finally:
            client.close()


class TestExtractJsonBlock:
    def test_simple_object(self) -> None:
        assert extract_json_block('pre {"a": 1} post') == '{"a": 1}'

    def test_nested_object(self) -> None:
        text = 'x {"a": {"b": [1, {"c": 2}]}} y'
        assert extract_json_block(text) == '{"a": {"b": [1, {"c": 2}]}}'

    def test_array(self) -> None:
        assert extract_json_block("[1, 2, 3]") == "[1, 2, 3]"

    def test_braces_inside_strings(self) -> None:
        text = '{"msg": "close } brace { and \\" quote"}'
        assert extract_json_block(text) == text

    def test_unbalanced_returns_none(self) -> None:
        assert extract_json_block('{"a": 1') is None

    def test_no_block_returns_none(self) -> None:
        assert extract_json_block("no json here") is None

    def test_empty_returns_none(self) -> None:
        assert extract_json_block("") is None

    def test_first_block_wins(self) -> None:
        text = '{"first": 1} then {"second": 2}'
        assert extract_json_block(text) == '{"first": 1}'


class TestStripMarkdownFences:
    def test_json_fence(self) -> None:
        assert strip_markdown_fences('```json\n{"a":1}\n```') == '{"a":1}'

    def test_plain_fence(self) -> None:
        assert strip_markdown_fences('```\n[1]\n```') == "[1]"

    def test_no_fence(self) -> None:
        assert strip_markdown_fences('{"a": 1}') == '{"a": 1}'

    def test_unterminated_fence_left_alone(self) -> None:
        text = '```json\n{"a": 1}'
        assert strip_markdown_fences(text) == text
