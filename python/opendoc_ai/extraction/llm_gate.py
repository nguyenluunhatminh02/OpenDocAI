"""LLM extraction gate - optional LLM-based KIE that merges with rule-based results.

This module provides a pipeline gate that optionally runs LLM-based key information
extraction and merges results with rule-based extraction. The LLM path is feature-flagged
by the ``llm_provider`` setting: when unset, the gate returns ``None`` and the pipeline
keeps rule-based extraction only.

Design principles:
- Never crash the pipeline on LLM errors
- Never log document content or API keys
- Rule-based values always win on conflict
- LLM fills gaps and adds fields with ``source="llm"``
- Conflicts keep rule-based value, add ``llm_value`` for review
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

__all__ = [
    "LlmError",
    "LlmClient",
    "LlmKieExtractor",
    "maybe_llm_extract",
    "DEFAULT_FIELD_HINTS",
]

logger = logging.getLogger(__name__)

DEFAULT_FIELD_HINTS = ("invoice_number", "total", "date", "vendor")


class LlmError(Exception):
    """Base exception for LLM-related errors."""

    pass


def _coerce_extra_headers(raw: Any) -> dict[str, str]:
    """Normalize ``llm_extra_headers`` into a plain ``{name: value}`` dict.

    ``Settings`` declares the field as ``tuple[str, ...]`` (``.env.example``
    documents JSON array entries like ``"Name: value"``), but tests and
    programmatic callers may pass a mapping. Accept both:

    * mapping  -> copied as-is;
    * sequence of ``"Name: value"`` strings -> split on the first colon;
    * sequence of ``(name, value)`` pairs    -> converted directly;
    * empty / None -> ``{}``.

    Raises:
        ValueError: if an entry cannot be interpreted as a header pair.
    """
    if not raw:
        return {}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        raise ValueError(f"llm_extra_headers must be a mapping or sequence, got {type(raw).__name__}")
    out: dict[str, str] = {}
    for item in raw:
        if isinstance(item, dict):
            out.update({str(k): str(v) for k, v in item.items()})
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            out[str(item[0])] = str(item[1])
        elif isinstance(item, str) and ":" in item:
            name, _, value = item.partition(":")
            name = name.strip()
            if not name:
                raise ValueError(f"invalid llm_extra_headers entry: {item!r}")
            out[name] = value.strip()
        else:
            raise ValueError(
                f"invalid llm_extra_headers entry {item!r}: expected 'Name: value' string or (name, value) pair"
            )
    return out


class LlmClient:
    """HTTP client for OpenAI-compatible chat completions API.

    Wraps httpx to call the chat completions endpoint with proper authentication,
    timeouts, and error handling. Raises :class:`LlmError` on any failure.
    """

    def __init__(self, settings: Any):
        """Initialize client from settings object.

        Args:
            settings: Settings object with llm_* attributes
        """
        self.api_key = getattr(settings, "llm_api_key", None)
        self.base_url = getattr(settings, "llm_base_url", None) or "https://api.openai.com/v1"
        self.model = getattr(settings, "llm_model", None) or "gpt-4o-mini"
        self.timeout = getattr(settings, "llm_timeout_seconds", 30.0)
        self.max_tokens = getattr(settings, "llm_max_tokens", 1024)
        self.temperature = getattr(settings, "llm_temperature", 0.0)
        self.extra_headers = _coerce_extra_headers(getattr(settings, "llm_extra_headers", None))
        self.provider = getattr(settings, "llm_provider", None)

    def chat_completion(self, messages: list[dict], **kwargs) -> dict:
        """Call chat completions endpoint and return response dict.

        Args:
            messages: List of message dicts with 'role' and 'content'
            **kwargs: Additional parameters for the API call

        Returns:
            Response dict from the API

        Raises:
            LlmError: On timeout, HTTP error, or any other failure
        """
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            **kwargs,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.post(url, json=payload, headers=headers)
                response.raise_for_status()
                return response.json()
        except httpx.TimeoutException as e:
            raise LlmError(f"LLM request timed out") from e
        except httpx.HTTPStatusError as e:
            raise LlmError(f"LLM HTTP status error: {e.response.status_code}") from e
        except httpx.HTTPError as e:
            raise LlmError(f"LLM HTTP error") from e
        except Exception as e:
            raise LlmError(f"LLM request failed") from e


class LlmKieExtractor:
    """Extract key information using LLM.

    Builds a prompt requesting specific fields, calls the LLM via :class:`LlmClient`,
    and parses the JSON response. Raises :class:`LlmError` on parsing failures.
    """

    def __init__(self, client: LlmClient):
        """Initialize extractor with an LLM client.

        Args:
            client: LlmClient instance for making API calls
        """
        self.client = client

    def extract(self, document_text: str, field_hints: list[str]) -> dict[str, Any]:
        """Extract fields from document text using LLM.

        Args:
            document_text: Plain text extracted from the document
            field_hints: List of field names to extract

        Returns:
            Dict mapping field names to extracted values

        Raises:
            LlmError: On API call failure or response parsing error
        """
        fields_str = ", ".join(field_hints)
        system_msg = (
            "You are a document information extractor. Extract the requested fields "
            "from the document text and return them as JSON. If a field is not found, "
            "set its value to null. Return ONLY valid JSON, no other text."
        )
        user_msg = (
            f"Extract these fields: {fields_str}\n\n"
            f"Document text:\n{document_text}\n\n"
            "Return JSON object with field names as keys."
        )

        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ]

        response = self.client.chat_completion(messages)

        try:
            content = response["choices"][0]["message"]["content"]
            result = json.loads(content)
            if not isinstance(result, dict):
                raise LlmError("LLM response is not a JSON object")
            return result
        except (KeyError, IndexError) as e:
            raise LlmError("LLM response missing expected fields") from e
        except json.JSONDecodeError as e:
            raise LlmError("LLM response is not valid JSON") from e


def validate_extraction(result: dict[str, Any], field_hints: list[str]) -> dict[str, Any]:
    """Validate extracted fields against expected schema.

    Filters the result to only include requested fields, dropping any extras.

    Args:
        result: Dict of extracted fields from LLM
        field_hints: List of expected field names

    Returns:
        Validated dict containing only the requested fields
    """
    validated = {}
    for field in field_hints:
        if field in result:
            validated[field] = result[field]
    return validated


def _extract_document_text(document: Any) -> str:
    """Extract plain text from a document object.

    Handles canonical documents with pages/elements, lists of pages/elements,
    and plain strings.

    Args:
        document: Document object, list, or string

    Returns:
        Concatenated text from the document
    """
    pages = getattr(document, "pages", None)
    if pages is not None:
        text_parts = []
        for page in pages:
            for element in getattr(page, "elements", []) or []:
                text = getattr(element, "text", "") or ""
                if text.strip():
                    text_parts.append(text)
        return "\n".join(text_parts)

    if isinstance(document, (list, tuple)):
        text_parts = []
        for item in document:
            if isinstance(item, dict):
                text = str(item.get("text", "") or "")
                if text.strip():
                    text_parts.append(text)
            else:
                text = getattr(item, "text", "") or ""
                if text.strip():
                    text_parts.append(text)
        return "\n".join(text_parts)

    if isinstance(document, str):
        return document

    return ""


def maybe_llm_extract(
    settings: Any,
    document: Any,
    existing_kie: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Optionally run LLM extraction and merge with rule-based results.

    This is the main pipeline gate function. It checks if LLM extraction is
    configured, runs it if so, and merges results with existing rule-based
    extraction.

    Args:
        settings: Settings object with llm_* configuration
        document: Document to extract from (canonical doc, list, or string)
        existing_kie: Existing rule-based extraction results (dict of field -> result)

    Returns:
        None if LLM is not configured (settings.llm_provider is falsy).
        Merged dict with LLM results on success.
        Error dict on LLM failure (never raises, pipeline continues).

    Merge strategy:
        - Rule-based fields are always kept
        - LLM fills gaps (fields not found by rules)
        - On conflict: keep rule-based value, add llm_value for review
        - Metadata includes {"llm": {"status": ..., ...}}
    """
    if not getattr(settings, "llm_provider", None):
        return None

    existing_kie = existing_kie or {}

    if existing_kie:
        # Union of existing KIE keys and default hints so the LLM can fill
        # gaps AND add new fields the rules missed.
        field_hints = list(dict.fromkeys([*existing_kie.keys(), *DEFAULT_FIELD_HINTS]))
    else:
        field_hints = list(DEFAULT_FIELD_HINTS)

    try:
        doc_text = _extract_document_text(document)
        if not doc_text.strip():
            return {**existing_kie, "llm": {"status": "skipped", "reason": "empty_document"}}

        client = LlmClient(settings)
        extractor = LlmKieExtractor(client)

        llm_result = extractor.extract(doc_text, field_hints)
        validated = validate_extraction(llm_result, field_hints)

        merged = dict(existing_kie)
        llm_metadata = {"status": "success", "fields_extracted": len(validated)}

        for field, llm_value in validated.items():
            if llm_value is None:
                continue

            existing_field = existing_kie.get(field)
            if existing_field is None:
                merged[field] = {
                    "value": llm_value,
                    "status": "found",
                    "source": "llm",
                }
            else:
                existing_value = (
                    existing_field.get("value") if isinstance(existing_field, dict) else existing_field
                )
                if existing_value is None or existing_value == "":
                    if isinstance(existing_field, dict):
                        filled = {**existing_field, "value": llm_value, "source": "llm"}
                        # Invariant (kie.py / llm_extractor.py): not_found => value is None.
                        # A successful gap fill must therefore leave not_found.
                        if filled.get("status") == "not_found":
                            filled["status"] = "found"
                        merged[field] = filled
                    else:
                        merged[field] = {"value": llm_value, "status": "found", "source": "llm"}
                elif existing_value != llm_value:
                    if isinstance(existing_field, dict):
                        merged[field] = {**existing_field, "llm_value": llm_value}
                    else:
                        merged[field] = {
                            "value": existing_value,
                            "status": "found",
                            "source": "rules",
                            "llm_value": llm_value,
                        }

        merged["llm"] = llm_metadata
        return merged

    except LlmError as e:
        logger.warning("LLM extraction failed: %s", str(e))
        return {**existing_kie, "llm": {"status": "error", "error_code": "LLM_UNAVAILABLE"}}
    except Exception as e:
        logger.warning("LLM extraction unexpected error: %s", str(e))
        return {**existing_kie, "llm": {"status": "error", "error_code": "LLM_UNAVAILABLE"}}
