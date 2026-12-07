"""Benchmark runner for document-intelligence engines.

The runner is deliberately engine-agnostic: callers provide a callable that
maps a document path to its extracted text.  For every manifest sample we
compare the produced text against ``ground_truth_text`` and report CER / WER.

CER and WER are computed through :mod:`opendoc_ai.eval.metrics` when that
module is available.  A small built-in Levenshtein fallback keeps this module
import-safe and functional on its own (the metrics module lives in a separate
slice of the project), while always preferring the shared implementation once
it is importable.

Manifest formats accepted by :func:`load_manifest`:

* a JSON array of samples,
* a JSON object ``{"samples": [...]}``,
* JSON Lines (one sample object per non-empty line),
* a plain Python sequence of sample mappings.
* each sample is ``{"id": str, "path": str, "ground_truth_text": str}``.

A failing sample never aborts the benchmark: the exception is caught and the
sample is recorded with ``cer``/``wer`` set to ``None`` plus an ``error`` field.
It is excluded from the aggregate.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "EvalSample",
    "load_manifest",
    "run_benchmark",
    "evaluate_sample",
]


@dataclass(frozen=True)
class EvalSample:
    """One benchmark item: a document path and its reference transcription."""

    id: str
    path: str
    ground_truth_text: str


# ---------------------------------------------------------------------------
# Manifest loading
# ---------------------------------------------------------------------------


def _coerce_sample(item: Mapping[str, Any], *, base_dir: Path, index: int) -> EvalSample:
    if not isinstance(item, Mapping):
        raise ValueError(f"manifest sample #{index} must be an object, got {type(item).__name__}")
    missing = [key for key in ("id", "path", "ground_truth_text") if key not in item]
    if missing:
        raise ValueError(f"manifest sample #{index} is missing keys: {', '.join(missing)}")

    sample_id = str(item["id"])
    ground_truth = item["ground_truth_text"]
    if not isinstance(ground_truth, str):
        raise ValueError(
            f"manifest sample #{index} ({sample_id!r}): ground_truth_text must be a string"
        )

    raw_path = Path(str(item["path"]))
    if not raw_path.is_absolute():
        raw_path = base_dir / raw_path

    return EvalSample(
        id=sample_id,
        path=str(raw_path.resolve()),
        ground_truth_text=ground_truth,
    )


def _parse_manifest_text(text: str, *, base_dir: Path) -> list[EvalSample]:
    stripped = text.strip()
    if not stripped:
        return []

    # JSON Lines: every non-empty line is a standalone JSON object.  Detected
    # when the payload is multi-line and every line independently starts with
    # "{" (a pretty-printed single object fails this and falls through).
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > 1 and all(line.lstrip().startswith("{") for line in lines):
        try:
            payloads = [json.loads(line) for line in lines]
        except json.JSONDecodeError:
            payloads = None
        if payloads is not None:
            return [
                _coerce_sample(item, base_dir=base_dir, index=i)
                for i, item in enumerate(payloads)
            ]

    data = json.loads(stripped)
    if isinstance(data, Mapping):
        if "samples" in data:
            data = data["samples"]
        elif {"id", "path", "ground_truth_text"} <= set(data):
            # A lone sample object is a valid one-item manifest.
            data = [data]
        else:
            raise ValueError(
                "manifest object must contain a 'samples' array or be a single sample"
            )
    if not isinstance(data, list):
        raise ValueError("manifest must be a JSON array or an object with a 'samples' array")

    return [_coerce_sample(item, base_dir=base_dir, index=i) for i, item in enumerate(data)]


def load_manifest(
    source: str | Path | Iterable[Mapping[str, Any]],
    *,
    base_dir: str | Path | None = None,
) -> list[EvalSample]:
    """Load benchmark samples from a manifest file or an in-memory sequence.

    Relative ``path`` values in a file-backed manifest are resolved against the
    manifest's directory, unless ``base_dir`` is provided — then that directory
    is used instead.  For an in-memory sequence the current working directory
    is used as the base (or ``base_dir`` when given).
    """

    if isinstance(source, (str, Path)):
        manifest_path = Path(source)
        text = manifest_path.read_text(encoding="utf-8")
        resolved_base = Path(base_dir).resolve() if base_dir is not None else manifest_path.parent.resolve()
        return _parse_manifest_text(text, base_dir=resolved_base)

    if isinstance(source, Mapping):
        raise ValueError("source must be a manifest path or a sequence of sample objects")

    seq_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
    return [
        _coerce_sample(item, base_dir=seq_base, index=i)
        for i, item in enumerate(source)
    ]


# ---------------------------------------------------------------------------
# Metrics (prefer opendoc_ai.eval.metrics, fall back to local Levenshtein)
# ---------------------------------------------------------------------------


def _metrics_module() -> Any | None:
    try:
        return importlib.import_module("opendoc_ai.eval.metrics")
    except Exception:  # pragma: no cover - depends on parallel module availability
        return None


def _lookup_metric(module: Any, names: Sequence[str]) -> Callable[..., Any] | None:
    for name in names:
        fn = getattr(module, name, None)
        if callable(fn):
            return fn
    return None


def _levenshtein(reference: Sequence[Any], hypothesis: Sequence[Any]) -> int:
    """Standard two-row Levenshtein edit distance over arbitrary sequences."""

    if not reference:
        return len(hypothesis)
    if not hypothesis:
        return len(reference)

    previous = list(range(len(hypothesis) + 1))
    for i, ref_item in enumerate(reference, start=1):
        current = [i]
        for j, hyp_item in enumerate(hypothesis, start=1):
            cost = 0 if ref_item == hyp_item else 1
            current.append(
                min(
                    previous[j] + 1,       # deletion
                    current[j - 1] + 1,    # insertion
                    previous[j - 1] + cost,  # substitution
                )
            )
        previous = current
    return previous[-1]


def _fallback_cer(reference: str, hypothesis: str) -> float:
    if not reference:
        return 0.0 if not hypothesis else 1.0
    return _levenshtein(reference, hypothesis) / len(reference)


def _fallback_wer(reference: str, hypothesis: str) -> float:
    ref_tokens = reference.split()
    hyp_tokens = hypothesis.split()
    if not ref_tokens:
        return 0.0 if not hyp_tokens else 1.0
    return _levenshtein(ref_tokens, hyp_tokens) / len(ref_tokens)


def _compute_cer(reference: str, hypothesis: str) -> float:
    module = _metrics_module()
    if module is not None:
        fn = _lookup_metric(module, ("cer", "character_error_rate", "CER"))
        if fn is not None:
            try:
                return float(fn(reference, hypothesis))
            except Exception:
                pass
    return _fallback_cer(reference, hypothesis)


def _compute_wer(reference: str, hypothesis: str) -> float:
    module = _metrics_module()
    if module is not None:
        fn = _lookup_metric(module, ("wer", "word_error_rate", "WER"))
        if fn is not None:
            try:
                return float(fn(reference, hypothesis))
            except Exception:
                pass
    return _fallback_wer(reference, hypothesis)


# ---------------------------------------------------------------------------
# Engine invocation and benchmark
# ---------------------------------------------------------------------------


def _coerce_engine_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, (bytes, bytearray)):
        return bytes(result).decode("utf-8", errors="replace")
    if isinstance(result, Mapping):
        for key in ("text", "markdown", "content"):
            if key in result and result[key] is not None:
                return str(result[key])
        raise TypeError(
            "engine returned a mapping without a 'text', 'markdown' or 'content' field"
        )
    for attribute in ("text", "markdown"):
        value = getattr(result, attribute, None)
        if isinstance(value, str):
            return value
    raise TypeError(f"engine returned unsupported type: {type(result).__name__}")


def evaluate_sample(
    sample: EvalSample,
    engine: Callable[[str], Any],
) -> dict[str, Any]:
    """Run the engine on one sample.

    Returns ``{id, cer, wer}`` on success, or ``{id, cer: None, wer: None,
    error}`` when the engine raises.
    """

    try:
        raw = engine(sample.path)
        hypothesis = _coerce_engine_text(raw)
        return {
            "id": sample.id,
            "cer": _compute_cer(sample.ground_truth_text, hypothesis),
            "wer": _compute_wer(sample.ground_truth_text, hypothesis),
        }
    except Exception as exc:  # a single sample must never abort the batch
        return {
            "id": sample.id,
            "cer": None,
            "wer": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def run_benchmark(
    samples: Iterable[EvalSample | Mapping[str, Any]],
    engine: Callable[[str], Any],
    *,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run ``engine`` over every sample and build a CER/WER report.

    ``engine`` receives the absolute document path as a ``str`` and may return
    a string, UTF-8 bytes, a mapping with a ``text`` field, or any object with
    a ``text``/``markdown`` attribute.

    The aggregate means are computed over successful samples only; failing
    samples are recorded individually with an ``error`` key and excluded.
    """

    if not callable(engine):
        raise TypeError("engine must be callable")

    resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()

    normalised: list[EvalSample] = []
    for index, sample in enumerate(samples):
        if isinstance(sample, EvalSample):
            normalised.append(sample)
        elif isinstance(sample, Mapping):
            normalised.append(_coerce_sample(sample, base_dir=resolved_base, index=index))
        else:
            raise ValueError(
                f"sample #{index} must be EvalSample or mapping, got {type(sample).__name__}"
            )

    results: list[dict[str, Any]] = []
    cer_values: list[float] = []
    wer_values: list[float] = []

    for sample in normalised:
        result = evaluate_sample(sample, engine)
        results.append(result)
        if result.get("cer") is not None and result.get("wer") is not None:
            cer_values.append(float(result["cer"]))
            wer_values.append(float(result["wer"]))

    count = len(cer_values)
    mean_cer = sum(cer_values) / count if count else 0.0
    mean_wer = sum(wer_values) / count if count else 0.0

    return {
        "samples": results,
        "aggregate": {
            "mean_cer": mean_cer,
            "mean_wer": mean_wer,
            "count": count,
        },
    }
