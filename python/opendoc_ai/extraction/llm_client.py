"""Minimal OpenAI-compatible chat client for JSON extraction.

Uses :mod:`httpx` only (no SDK, no heavy LLM dependency). The client is
feature-flagged: build it via :meth:`LlmClient.from_env`, which raises
:class:`LlmConfigError` when ``OPENDOC_LLM_PROVIDER`` (or the required
base URL / API key / model) is unset -- so the default test suite and any
deployment without an LLM provider never opens a network connection.

Security rules:

- the API key is only ever sent as the ``Authorization: Bearer`` header;
- error messages never contain the API key, never echo ``Authorization``
  values, and truncate response bodies to 200 characters;
- document / prompt content is never logged (this module does not log).
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Iterable, Mapping

import httpx

__all__ = [
    "LlmError",
    "LlmConfigError",
    "LlmTimeoutError",
    "LlmClient",
    "extract_json_block",
    "strip_markdown_fences",
]

# Maximum response-body characters embedded in an error message.
_BODY_SNIPPET_LIMIT = 200

# ```json ... ``` / ``` ... ``` (language tag optional).
_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*[ \t]*\r?\n?(.*?)```", re.DOTALL)

# Authorization: <anything> / authorization=<anything>
_AUTH_HEADER_RE = re.compile(r"(?i)(authorization\s*[:=]\s*)(\S+(?:[ \t]+\S+)?)")
# Bearer <token>
_BEARER_RE = re.compile(r"(?i)(bearer[ \t]+)([A-Za-z0-9._~+/=-]+)")


class LlmError(Exception):
    """Any LLM request / response failure.

    Attributes
    ----------
    status:
        HTTP status code when the failure came from a non-2xx response,
        otherwise ``None``.
    body:
        Sanitized (redacted + truncated) response-body snippet, or ``None``.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class LlmConfigError(LlmError):
    """Missing or incomplete LLM configuration (feature flag off)."""


class LlmTimeoutError(LlmError):
    """The LLM request timed out."""


def _redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Redact Authorization values, Bearer tokens and known secrets."""
    text = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", text)
    text = _BEARER_RE.sub(r"\1[REDACTED]", text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def _sanitize_body(body: str, secrets: Iterable[str] = ()) -> str:
    """Redact secrets first, then truncate so a cut cannot expose a prefix."""
    return _redact(body, secrets)[:_BODY_SNIPPET_LIMIT]


def strip_markdown_fences(text: str) -> str:
    """Return the content of the first markdown code fence, else ``text``."""
    match = _FENCE_RE.search(text)
    if match:
        return match.group(1).strip()
    return text.strip()


def extract_json_block(text: str) -> str | None:
    """Return the first balanced ``{...}`` or ``[...]`` block in ``text``.

    String literals (double-quoted, with backslash escapes) are respected so
    braces inside JSON strings do not terminate the block early. Returns
    ``None`` when no balanced block exists.
    """
    if not text:
        return None

    start: int | None = None
    for index, char in enumerate(text):
        if char in "{[":
            start = index
            break
    if start is None:
        return None

    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]":
            if not stack:
                return None
            stack.pop()
            if not stack:
                return text[start : index + 1]
    return None


class LlmClient:
    """Thin OpenAI-compatible ``/chat/completions`` client."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 30.0,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url or not str(base_url).strip():
            raise LlmConfigError("base_url is required for LlmClient")
        if not api_key or not str(api_key).strip():
            raise LlmConfigError("api_key is required for LlmClient")
        if not model or not str(model).strip():
            raise LlmConfigError("model is required for LlmClient")

        self.base_url = str(base_url).rstrip("/")
        self.api_key = str(api_key)
        self.model = str(model)
        self.timeout = float(timeout)
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self._endpoint = f"{self.base_url}/chat/completions"
        self._client = httpx.Client(
            timeout=self.timeout,
            transport=transport,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> "LlmClient":
        """Build a client from ``OPENDOC_LLM_*`` variables.

        Raises :class:`LlmConfigError` when ``OPENDOC_LLM_PROVIDER`` is unset
        (LLM paths are disabled by default) or when a required setting is
        missing. Never opens a network connection on failure.
        """
        source: Mapping[str, str] = os.environ if env is None else env

        provider = (source.get("OPENDOC_LLM_PROVIDER") or "").strip()
        if not provider:
            raise LlmConfigError(
                "OPENDOC_LLM_PROVIDER is not set; LLM extraction is disabled"
            )

        api_key = (source.get("OPENDOC_LLM_API_KEY") or "").strip()
        base_url = (source.get("OPENDOC_LLM_BASE_URL") or "").strip()
        model = (source.get("OPENDOC_LLM_MODEL") or "").strip()
        if not base_url:
            raise LlmConfigError("OPENDOC_LLM_BASE_URL is not set")
        if not api_key:
            raise LlmConfigError("OPENDOC_LLM_API_KEY is not set")
        if not model:
            raise LlmConfigError("OPENDOC_LLM_MODEL is not set")

        timeout = float(source.get("OPENDOC_LLM_TIMEOUT_SECONDS") or 30.0)
        max_tokens = int(source.get("OPENDOC_LLM_MAX_TOKENS") or 1024)
        temperature = float(source.get("OPENDOC_LLM_TEMPERATURE") or 0.0)
        return cls(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout=timeout,
            max_tokens=max_tokens,
            temperature=temperature,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "LlmClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def chat_json(
        self,
        system: str,
        user: str,
        schema_hint: str = "",
    ) -> dict[str, Any]:
        """Call ``/chat/completions`` and parse the reply as a JSON object."""
        system_content = system
        if schema_hint:
            system_content = (
                f"{system}\n\nReturn a single JSON object. Schema hint:\n{schema_hint}"
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": user},
            ],
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }

        try:
            response = self._client.post(self._endpoint, json=payload)
        except httpx.TimeoutException as exc:
            raise LlmTimeoutError(
                f"LLM request timed out after {self.timeout:g}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise LlmError(
                f"LLM request failed: {_sanitize_body(str(exc), (self.api_key,))}"
            ) from exc

        if response.status_code < 200 or response.status_code >= 300:
            raw = _sanitize_body(
                response.text or "", secrets=(self.api_key,)
            )
            raise LlmError(
                f"LLM request failed with status {response.status_code}: {raw}",
                status=response.status_code,
                body=raw,
            )

        try:
            envelope = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            snippet = _sanitize_body(response.text or "", (self.api_key,))
            raise LlmError(
                f"LLM response is not valid JSON: {snippet}", status=200, body=snippet
            ) from exc

        content = self._extract_content(envelope)
        return self._parse_json_content(content)

    def _extract_content(self, envelope: Any) -> str:
        try:
            content = envelope["choices"][0]["message"]["content"]
        except (TypeError, KeyError, IndexError) as exc:
            raise LlmError(
                "LLM response is missing choices[0].message.content"
            ) from exc
        if content is None:
            raise LlmError("LLM response content is null")
        if not isinstance(content, str):
            raise LlmError(
                f"LLM response content is not a string "
                f"(got {type(content).__name__})"
            )
        return content

    def _parse_json_content(self, content: str) -> dict[str, Any]:
        candidates = [content, strip_markdown_fences(content)]
        block = extract_json_block(candidates[-1])
        if block:
            candidates.append(block)
        block_orig = extract_json_block(content)
        if block_orig:
            candidates.append(block_orig)

        last_error: Exception | None = None
        seen: set[str] = set()
        for candidate in candidates:
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            try:
                parsed = json.loads(candidate)
            except (ValueError, json.JSONDecodeError) as exc:
                last_error = exc
                continue
            if isinstance(parsed, dict):
                return parsed
            raise LlmError(
                f"LLM JSON must be an object, got {type(parsed).__name__}"
            )

        snippet = _sanitize_body(content, (self.api_key,))
        raise LlmError(
            f"LLM response is not valid JSON: {snippet}",
            body=snippet,
        ) from last_error
