"""Evidence-grounded LLM key-information extraction (Master Plan section 14.4).

The extractor is intentionally *defensive*: the model output is never trusted.

- ``evidence_element_id`` is validated against the ids of the document that was
  actually sent.  Unknown ids are dropped (marked ``evidence_valid=False``);
  the model cannot point at elements it never saw.
- Every non-null ``value`` is re-checked against the document text
  (Unicode NFC + case-folding substring test).  Values that do not appear in
  any element are marked ``grounded=False`` and listed under ``ungrounded``.
- ``status="not_found"`` always forces ``value=None`` -- the model may not
  return both.
- Nothing from the document is ever logged; only provider/model/prompt
  version and token usage leave this module.

Feature flag: the extractor raises :class:`ConfigError` ("LLM not configured")
when it is constructed without a client / with no provider configured, so
callers must gate the network path themselves.  The default test suite
therefore never touches the network.

``llm_client`` is any object exposing::

    chat_json(system: str, user: str) -> str | dict

(preferred; :class:`opendoc_ai.extraction.llm_client.LlmClient` and the
pipeline gate's bridge both implement it) or the legacy hook::

    complete(system: str, user: str) -> str | dict

returning either raw JSON text or a dict such as ``{"content": "...",
"usage": {...}, "model": "..."}`` (an already-parsed ``{"fields": [...]}``
payload is also accepted, which is what test fakes return).

Pure standard library plus the project's own prompt builder -- no heavy
dependency (langchain/openai/...) is imported, so ``import`` stays cheap and
offline.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Mapping

from opendoc_ai.extraction.llm_prompts import build_extraction_prompt

__all__ = [
    "ConfigError",
    "LlmExtractionError",
    "LlmKieExtractor",
    "normalize_for_grounding",
]


class ConfigError(RuntimeError):
    """A feature was used without being configured (feature-flag gate)."""


class LlmExtractionError(RuntimeError):
    """The LLM response could not be understood (malformed JSON / schema).

    The message never contains document content, prompts or API keys.
    """


_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$", re.MULTILINE)


def normalize_for_grounding(text: str) -> str:
    """NFC-normalize then case-fold, as required by the groundedness check."""
    return unicodedata.normalize("NFC", text).casefold()


def _coerce_payload(response: Any) -> tuple[dict[str, Any] | list[Any], dict[str, Any]]:
    """Turn a client response into ``(payload, usage)``.

    Accepts raw JSON text, ``{"content": "<json>"}``-style envelopes and
    already-parsed payloads.  Raises :class:`LlmExtractionError` on anything
    that is not a JSON object/array describing fields.
    """
    usage: dict[str, Any] = {}
    text: str | None = None

    if isinstance(response, str):
        text = response
    elif isinstance(response, Mapping):
        usage = dict(response.get("usage") or {})
        inner = None
        for key in ("content", "text", "message", "output", "json", "body"):
            value = response.get(key)
            if isinstance(value, str):
                text = value
                break
            if isinstance(value, (dict, list)):
                inner = value
                break
        if inner is None:
            if isinstance(response.get("fields"), list) or isinstance(
                response, list
            ):
                inner = dict(response)
            elif "content" not in response:
                # Already a parsed payload without a content envelope.
                inner = dict(response)
        if inner is not None:
            return inner, usage
    elif isinstance(response, list):
        return response, usage
    else:
        raise LlmExtractionError(
            f"unsupported LLM response type: {type(response).__name__}"
        )

    if text is None:
        raise LlmExtractionError("LLM response contained no content")
    cleaned = _FENCE_RE.sub("", text.strip()).strip()
    if not cleaned:
        raise LlmExtractionError("LLM returned empty content")
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise LlmExtractionError("LLM response was not valid JSON") from exc
    if isinstance(parsed, Mapping):
        parsed = dict(parsed)
        if isinstance(parsed.get("usage"), dict) and not usage:
            usage = dict(parsed["usage"])
    if not isinstance(parsed, (dict, list)):
        raise LlmExtractionError("LLM response JSON must be an object or array")
    return parsed, usage


def _iter_elements(document: Any) -> list[Any]:
    """Flatten every element of a canonical document (page order preserved)."""
    elements: list[Any] = []
    for page in getattr(document, "pages", None) or []:
        elements.extend(list(getattr(page, "elements", None) or []))
    return elements


def _element_page(element: Any) -> Any:
    page_number = getattr(element, "page_number", None)
    if page_number is not None:
        return page_number
    provenance = getattr(element, "provenance", None)
    if provenance is not None:
        return getattr(provenance, "page_number", None)
    return None


def _element_id(element: Any) -> str | None:
    if isinstance(element, Mapping):
        value = element.get("id") or element.get("element_id")
    else:
        value = getattr(element, "id", None)
    return str(value) if value is not None else None


def _element_text(element: Any) -> str:
    if isinstance(element, Mapping):
        return str(element.get("text", "") or "")
    return str(getattr(element, "text", "") or "")


class LlmKieExtractor:
    """LLM-backed KIE with mandatory evidence grounding.

    Parameters
    ----------
    llm_client:
        Object exposing ``chat_json(system, user)`` (preferred) or the legacy
        ``complete(system, user)``.  ``None`` (or an unset provider) makes
        :meth:`extract` raise :class:`ConfigError`, so the caller must gate on
        ``OPENDOC_LLM_PROVIDER`` before reaching the network path.
    prompt_version:
        Version tag recorded in the result for cost/quality tracking.
    instruct_tag:
        Feature-flag marker embedded in the system instruction.
    provider / model:
        Defaults read from the client's own ``provider``/``model`` attributes
        when not given explicitly.
    """

    def __init__(
        self,
        llm_client: Any,
        prompt_version: str = "kie-v1",
        *,
        instruct_tag: str = "opendoc-llm-v1",
        provider: str | None = None,
        model: str | None = None,
    ) -> None:
        self.llm_client = llm_client
        self.prompt_version = prompt_version
        self.instruct_tag = instruct_tag
        self._provider_override = provider
        self._model_override = model

    # -- configuration gate ------------------------------------------------
    def _require_client(self) -> Any:
        if self.llm_client is None:
            raise ConfigError("LLM not configured")
        client_provider = getattr(self.llm_client, "provider", None)
        if client_provider is None and self._provider_override is None:
            raise ConfigError("LLM not configured")
        return self.llm_client

    @property
    def provider(self) -> str | None:
        if self._provider_override is not None:
            return self._provider_override
        return getattr(self.llm_client, "provider", None) if self.llm_client else None

    @property
    def model(self) -> str | None:
        if self._model_override is not None:
            return self._model_override
        return getattr(self.llm_client, "model", None) if self.llm_client else None

    # -- public API --------------------------------------------------------
    def extract(self, document: Any, field_hints: list[str]) -> dict[str, Any]:
        """Extract ``field_hints`` from ``document`` with grounded evidence.

        Returns ``{"provider", "model", "prompt_version", "fields",
        "ungrounded", "usage"}``.
        """
        client = self._require_client()

        elements = _iter_elements(document)
        valid_ids = {eid for eid in (_element_id(e) for e in elements) if eid}
        normalized_texts = [
            normalize_for_grounding(_element_text(e)) for e in elements
        ]

        prompt = build_extraction_prompt(
            elements, list(field_hints), instruct_tag=self.instruct_tag
        )
        # Prefer the real client interface (chat_json); keep ``complete`` as a
        # legacy fallback for lightweight fakes/adapters.
        if hasattr(client, "chat_json"):
            response = client.chat_json(system=prompt["system"], user=prompt["user"])
        else:
            response = client.complete(system=prompt["system"], user=prompt["user"])
        payload, usage = _coerce_payload(response)

        raw_fields = self._extract_raw_fields(payload)

        provider = getattr(response, "provider", None) or self.provider
        if isinstance(response, Mapping):
            provider = response.get("provider") or provider
        model = None
        if isinstance(response, Mapping):
            model = response.get("model")
        model = model or self.model

        fields: list[dict[str, Any]] = []
        ungrounded: list[str] = []
        for item in raw_fields:
            field = self._sanitize_field(item, valid_ids, normalized_texts)
            if field is None:
                continue
            if field["status"] == "found" and not field["grounded"]:
                ungrounded.append(field["name"])
            fields.append(field)

        return {
            "provider": provider,
            "model": model,
            "prompt_version": self.prompt_version,
            "fields": fields,
            "ungrounded": ungrounded,
            "usage": usage,
        }

    # -- internals ---------------------------------------------------------
    @staticmethod
    def _extract_raw_fields(payload: Any) -> list[Mapping[str, Any]]:
        if isinstance(payload, Mapping):
            candidate = payload.get("fields")
            if candidate is None and isinstance(payload.get("data"), Mapping):
                candidate = payload["data"].get("fields")
            if candidate is None:
                raise LlmExtractionError("LLM response JSON has no 'fields' array")
        elif isinstance(payload, list):
            candidate = payload
        else:  # pragma: no cover - _coerce_payload already validated types
            raise LlmExtractionError("LLM response JSON must be an object or array")
        if not isinstance(candidate, list):
            raise LlmExtractionError("'fields' must be a JSON array")
        return [f for f in candidate if isinstance(f, Mapping)]

    def _sanitize_field(
        self,
        item: Mapping[str, Any],
        valid_ids: set[str],
        normalized_texts: list[str],
    ) -> dict[str, Any] | None:
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        name = name.strip()

        raw_status = item.get("status")
        status = raw_status if isinstance(raw_status, str) else "found"
        status = status.strip().lower()

        value = item.get("value")
        if value is not None and not isinstance(value, str):
            value = str(value)

        evidence_id = item.get("evidence_element_id")
        if evidence_id is not None:
            evidence_id = str(evidence_id)
        page = item.get("page")
        if page is not None:
            try:
                page = int(page)
            except (TypeError, ValueError):
                page = None

        evidence_valid = True
        if evidence_id is not None and evidence_id not in valid_ids:
            # Never trust a model-provided id outside the document.
            evidence_id = None
            evidence_valid = False
            page = None

        if status == "not_found":
            value = None
            evidence_id = None
            page = None
            grounded = True
        elif value is None or value == "":
            status = "not_found"
            grounded = True
            page = None if evidence_id is None else page
        else:
            if status not in ("found", "uncertain"):
                status = "found"
            needle = normalize_for_grounding(value)
            grounded = bool(needle) and any(
                needle in haystack for haystack in normalized_texts
            )
            if evidence_id is None:
                page = None

        confidence: float | None
        raw_confidence = item.get("confidence")
        try:
            confidence = float(raw_confidence) if raw_confidence is not None else None
        except (TypeError, ValueError):
            confidence = None
        if confidence is not None and not (0.0 <= confidence <= 1.0):
            confidence = None

        return {
            "name": name,
            "value": value,
            "confidence": confidence,
            "evidence_element_id": evidence_id,
            "page": page,
            "status": status,
            "grounded": grounded,
            "evidence_valid": evidence_valid,
        }
