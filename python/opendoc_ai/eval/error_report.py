"""Error report builder for benchmark runs (Master Plan §15.5).

Pure functions only — no filesystem, no network, no engine calls.  Given the
per-sample results produced by :func:`opendoc_ai.eval.runner.run_benchmark`
(or the ``benchmarks/runner.py`` harness), :func:`build_error_report`
buckets every sample into the §15.5 failure taxonomy:

* ``missing_text``
* ``wrong_char_diacritic``
* ``duplicate_text``
* ``wrong_reading_order``
* ``table_cell_error``
* ``wrong_element_type``
* ``bad_bbox``
* ``header_footer_contamination``
* ``page_failure``
* ``hallucination``

Classification combines three signals, in this order of authority:

1. **Engine error** — a sample with an ``error`` key (or ``status ==
   "error"``, or ``cer is None``) is a ``page_failure`` and nothing else: the
   document produced no usable output.
2. **Warning codes** — quality warnings attached to the sample
   (``warnings``: strings, ``{"code": ...}`` mappings, or objects with a
   ``code`` attribute) map to structural buckets via
   :data:`WARNING_CODE_TO_BUCKET`.  A sample may land in several buckets.
3. **CER/WER thresholds** — when no explicit ``failure_class`` is supplied,
   the text-level class is derived from character counts and CER:
   empty hypothesis → ``missing_text``; hypothesis far longer than the
   reference (or reference empty with non-empty hypothesis) →
   ``hallucination``; CER at/above :data:`CER_FAIL_THRESHOLD` →
   ``wrong_char_diacritic``.

An explicit non-``ok`` ``failure_class`` on the sample wins over the
threshold derivation (aliases used by ``benchmarks/runner.py`` —
``hallucinated_extraction``, ``wrong_character_diacritic`` — are mapped to the
§15.5 names).  Warning-derived buckets are merged in either case.

:func:`render_markdown` turns the report dict into a human-readable Markdown
document.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = [
    "FAILURE_TAXONOMY",
    "CER_FAIL_THRESHOLD",
    "HALLUCINATION_RATIO",
    "WARNING_CODE_TO_BUCKET",
    "FAILURE_CLASS_ALIASES",
    "build_error_report",
    "render_markdown",
]

# The ten buckets of Master Plan §15.5, in plan order.
FAILURE_TAXONOMY: tuple[str, ...] = (
    "missing_text",
    "wrong_char_diacritic",
    "duplicate_text",
    "wrong_reading_order",
    "table_cell_error",
    "wrong_element_type",
    "bad_bbox",
    "header_footer_contamination",
    "page_failure",
    "hallucination",
)

# A sample whose CER reaches this value is bucketed as a character-level
# transcription failure (wrong characters / missing Vietnamese diacritics).
CER_FAIL_THRESHOLD: float = 0.05

# Hypothesis longer than ``HALLUCINATION_RATIO * max(ref_chars, 1)`` is
# treated as hallucinated extraction (the engine invented content).
HALLUCINATION_RATIO: float = 3.0

# Quality warning codes (see opendoc_ai.quality) that signal a §15.5 bucket.
# Codes absent from this map (e.g. OCR_LOW_CONFIDENCE, UNSUPPORTED_LANGUAGE)
# are advisory and do not, on their own, classify a sample as a failure.
WARNING_CODE_TO_BUCKET: dict[str, str] = {
    # Text presence.
    "MISSING_TEXT": "missing_text",
    "EMPTY_PAGE": "missing_text",
    "EMPTY_DOCUMENT": "missing_text",
    "LOW_TEXT_COVERAGE": "missing_text",
    # Character / diacritic quality.
    "GARBLED_TEXT_SUSPECTED": "wrong_char_diacritic",
    # Structure.
    "DUPLICATE_TEXT_SUSPECTED": "duplicate_text",
    "READING_ORDER_AMBIGUOUS": "wrong_reading_order",
    "TABLE_STRUCTURE_UNCERTAIN": "table_cell_error",
    "TABLE_CELL_ERROR": "table_cell_error",
    "WRONG_ELEMENT_TYPE": "wrong_element_type",
    "ELEMENT_TYPE_MISMATCH": "wrong_element_type",
    "BAD_BBOX": "bad_bbox",
    "BBOX_OUT_OF_RANGE": "bad_bbox",
    "HEADER_FOOTER_CONTAMINATION": "header_footer_contamination",
    "HEADER_FOOTER_SUSPECTED": "header_footer_contamination",
    # Whole-sample failure.
    "PAGE_RENDER_FAILED": "page_failure",
    "PAGE_DECODE_FAILED": "page_failure",
    "PAGE_FAILURE": "page_failure",
}

# Aliases accepted in a sample's ``failure_class`` (the benchmarks harness
# predates the §15.5 naming and emits the first two).
FAILURE_CLASS_ALIASES: dict[str, str] = {
    "hallucinated_extraction": "hallucination",
    "wrong_character_diacritic": "wrong_char_diacritic",
}

# Canonical buckets for the text-level (CER/WER) classification.
_TEXT_BUCKETS: frozenset[str] = frozenset(
    {"missing_text", "wrong_char_diacritic", "hallucination"}
)


# ---------------------------------------------------------------------------
# Input helpers
# ---------------------------------------------------------------------------


def _as_number(value: Any) -> float | None:
    """Coerce a metric to ``float``; return ``None`` for missing/NaN/inf."""

    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _warning_codes(raw: Any) -> list[str]:
    """Extract warning codes from strings, mappings, or objects with .code."""

    if raw is None:
        return []
    if isinstance(raw, (str, bytes)):
        return [raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw]
    if isinstance(raw, Mapping):
        code = raw.get("code")
        return [str(code)] if code else []
    if hasattr(raw, "code"):
        code = getattr(raw, "code")
        return [str(code)] if code else []
    # A plain sequence of the above.
    if isinstance(raw, Iterable):
        codes: list[str] = []
        for item in raw:
            codes.extend(_warning_codes(item))
        return codes
    return []


def _sample_id(result: Mapping[str, Any], index: int) -> str:
    for key in ("id", "sample_id", "name"):
        value = result.get(key)
        if value is not None:
            return str(value)
    return f"sample_{index}"


def _has_engine_error(result: Mapping[str, Any]) -> bool:
    if result.get("error"):
        return True
    if str(result.get("status", "")).lower() in {"error", "failed"}:
        return True
    return False


def _resolve_failure_class(value: Any) -> str | None:
    """Normalise an explicit ``failure_class`` to a §15.5 bucket name."""

    if value is None:
        return None
    name = str(value).strip().lower()
    if not name or name == "ok":
        return None
    name = FAILURE_CLASS_ALIASES.get(name, name)
    return name if name in FAILURE_TAXONOMY else None


def _classify_text(result: Mapping[str, Any], cer: float | None) -> str | None:
    """Derive the text-level bucket from char counts / CER (first match)."""

    ref_text = result.get("ref_text", result.get("reference_text"))
    hyp_text = result.get("hyp_text", result.get("hypothesis_text"))
    if isinstance(ref_text, str) and isinstance(hyp_text, str):
        ref_chars = len(ref_text)
        hyp_chars = len(hyp_text)
        if ref_text.strip() and not hyp_text.strip():
            return "missing_text"
        if hyp_text.strip() and not ref_text.strip():
            return "hallucination"
        if hyp_chars > HALLUCINATION_RATIO * max(ref_chars, 1):
            return "hallucination"
    else:
        ref_chars = _as_number(result.get("ref_chars"))
        hyp_chars = _as_number(result.get("hyp_chars"))
        if ref_chars is not None and hyp_chars is not None:
            if ref_chars > 0 and hyp_chars == 0:
                return "missing_text"
            if hyp_chars > HALLUCINATION_RATIO * max(ref_chars, 1):
                return "hallucination"
            if ref_chars == 0 and hyp_chars > 0:
                return "hallucination"

    if cer is not None and cer >= CER_FAIL_THRESHOLD:
        return "wrong_char_diacritic"
    return None


# ---------------------------------------------------------------------------
# build_error_report
# ---------------------------------------------------------------------------


def build_error_report(
    per_sample_results: Sequence[Mapping[str, Any]],
    *,
    engine: str,
    dataset_version: Any,
    hardware: Mapping[str, Any] | None = None,
    timings: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the §15.5 error report from per-sample benchmark results.

    Args:
        per_sample_results: One mapping per benchmark sample.  Recognised
            keys: ``id``, ``cer``, ``wer``, ``status``, ``error``,
            ``failure_class``, ``warnings`` (strings / ``{"code": ...}`` /
            objects with ``.code``), optional ``ref_text``/``hyp_text`` or
            ``ref_chars``/``hyp_chars`` for missing/hallucination detection.
        engine: Engine name (and optionally version) the run belongs to.
        dataset_version: Dataset version identifier — a version string or
            any JSON-serialisable descriptor (e.g. the manifest summary).
        hardware: Hardware descriptor recorded with the run (CPU, RAM, …).
            Defaults to ``{}``.
        timings: Runtime/memory measurements recorded with the run
            (required — §15.5 mandates runtime in every report).

    Returns:
        A JSON-serialisable dict with ``engine``, ``dataset_version``,
        ``hardware``, ``timings``, ``thresholds``, ``sample_count``,
        ``failure_taxonomy`` (``buckets``, ``counts`` incl. ``ok``,
        ``failed``, ``sample_ids``), and per-sample ``samples`` entries.
    """

    if isinstance(per_sample_results, Mapping):
        raise TypeError(
            "per_sample_results must be a sequence of sample mappings, "
            f"got {type(per_sample_results).__name__}"
        )
    if not isinstance(timings, Mapping):
        raise TypeError(f"timings must be a mapping, got {type(timings).__name__}")
    if hardware is not None and not isinstance(hardware, Mapping):
        raise TypeError(f"hardware must be a mapping, got {type(hardware).__name__}")

    counts: dict[str, int] = {bucket: 0 for bucket in FAILURE_TAXONOMY}
    sample_ids: dict[str, list[str]] = {bucket: [] for bucket in FAILURE_TAXONOMY}
    samples: list[dict[str, Any]] = []
    ok_count = 0

    for index, result in enumerate(per_sample_results):
        if not isinstance(result, Mapping):
            raise ValueError(
                f"per_sample_results[{index}] must be a mapping, "
                f"got {type(result).__name__}"
            )

        sample_id = _sample_id(result, index)
        cer = _as_number(result.get("cer"))
        wer = _as_number(result.get("wer"))

        # 1. Engine error ⇒ page_failure only (no usable output).
        if _has_engine_error(result) or cer is None:
            buckets: set[str] = {"page_failure"}
            reason = "engine_error"
        else:
            # 2. Warning codes → structural buckets (may be several).
            buckets = set()
            warning_buckets = set()
            for code in _warning_codes(result.get("warnings")):
                bucket = WARNING_CODE_TO_BUCKET.get(str(code).strip().upper())
                if bucket is not None:
                    buckets.add(bucket)
                    warning_buckets.add(bucket)

            # 3. Text-level class: explicit failure_class wins over thresholds.
            explicit_class = _resolve_failure_class(result.get("failure_class"))
            text_bucket = explicit_class
            if text_bucket is None:
                text_bucket = _classify_text(result, cer)
            if text_bucket is not None:
                buckets.add(text_bucket)

            # Determine reason based on classification source.
            if explicit_class is not None:
                reason = "explicit"
            elif warning_buckets:
                reason = "warning_codes"
            elif text_bucket is not None:
                reason = "thresholds"
            else:
                reason = "ok"

        buckets = {b for b in buckets if b in FAILURE_TAXONOMY}
        ordered = [bucket for bucket in FAILURE_TAXONOMY if bucket in buckets]

        if ordered:
            for bucket in ordered:
                counts[bucket] += 1
                sample_ids[bucket].append(sample_id)
        else:
            ok_count += 1

        entry: dict[str, Any] = {
            "id": sample_id,
            "failure_class": ordered[0] if ordered else "ok",
            "buckets": ordered,
            "cer": cer,
            "wer": wer,
            "warnings": _warning_codes(result.get("warnings")),
            "reason": reason,
        }
        if result.get("error"):
            entry["error"] = str(result["error"])
        samples.append(entry)

    total = len(samples)
    return {
        "schema_version": "1.0",
        "engine": engine,
        "dataset_version": dataset_version,
        "hardware": dict(hardware) if hardware else {},
        "timings": dict(timings),
        "thresholds": {
            "cer_fail": CER_FAIL_THRESHOLD,
            "hallucination_ratio": HALLUCINATION_RATIO,
        },
        "sample_count": total,
        "failure_taxonomy": {
            "buckets": list(FAILURE_TAXONOMY),
            "counts": {**counts, "ok": ok_count},
            "failed": total - ok_count,
            "sample_ids": {k: v for k, v in sample_ids.items() if v},
        },
        "samples": samples,
    }


# ---------------------------------------------------------------------------
# render_markdown
# ---------------------------------------------------------------------------


def _format_value(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render an error report (from :func:`build_error_report`) as Markdown.

    The output mirrors the plan's §15.5 checklist: engine/version/config,
    dataset version, aggregated taxonomy counts, per-sample metrics, runtime
    and memory.  Pure string formatting — no I/O.
    """

    taxonomy = report.get("failure_taxonomy", {}) or {}
    counts = taxonomy.get("counts", {}) or {}
    buckets = taxonomy.get("buckets", list(FAILURE_TAXONOMY))
    samples = report.get("samples", []) or []
    hardware = report.get("hardware", {}) or {}
    timings = report.get("timings", {}) or {}
    thresholds = report.get("thresholds", {}) or {}

    lines = [
        "# Error report",
        "",
        f"- Engine: {report.get('engine', 'n/a')}",
        f"- Dataset version: {_format_value(report.get('dataset_version'))}",
        f"- Samples: {report.get('sample_count', len(samples))}",
        f"- Failed samples: {taxonomy.get('failed', 0)}",
        "",
        "## Failure taxonomy (Master Plan §15.5)",
        "",
        "| Bucket | Count |",
        "|--------|-------|",
    ]
    for bucket in buckets:
        lines.append(f"| {bucket} | {counts.get(bucket, 0)} |")
    lines.append(f"| ok | {counts.get('ok', 0)} |")
    lines += [
        "",
        "## Thresholds",
        "",
        f"- CER fail threshold: {thresholds.get('cer_fail', CER_FAIL_THRESHOLD)}",
        f"- Hallucination ratio: {thresholds.get('hallucination_ratio', HALLUCINATION_RATIO)}",
        "",
        "## Timings",
        "",
    ]
    if timings:
        for key in sorted(timings):
            lines.append(f"- {key}: {_format_value(timings[key])}")
    else:
        lines.append("- n/a")

    lines += ["", "## Hardware", ""]
    if hardware:
        for key in sorted(hardware):
            lines.append(f"- {key}: {_format_value(hardware[key])}")
    else:
        lines.append("- n/a")

    lines += [
        "",
        "## Per-sample results",
        "",
        "| id | failure_class | CER | WER | buckets |",
        "|----|---------------|-----|-----|---------|",
    ]
    for sample in samples:
        sample_id = sample.get("id", "n/a")
        failure_class = sample.get("failure_class", "ok")
        cer = sample.get("cer")
        wer = sample.get("wer")
        cer_str = _format_value(cer) if cer is not None else "n/a"
        wer_str = _format_value(wer) if wer is not None else "n/a"
        bucket_list = ", ".join(sample.get("buckets", [])) or "—"
        lines.append(
            f"| {sample_id} | {failure_class} | {cer_str} | {wer_str} | {bucket_list} |"
        )

    lines.append("")
    return "\n".join(lines)