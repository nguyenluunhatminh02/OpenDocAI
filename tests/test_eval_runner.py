from __future__ import annotations

import json
from pathlib import Path

import pytest

from opendoc_ai.eval.runner import (
    EvalSample,
    evaluate_sample,
    load_manifest,
    run_benchmark,
)


def _make_corpus(tmp_path: Path) -> dict[str, str]:
    """Create dummy document files and return {name: path}."""
    corpus: dict[str, str] = {}
    for name in ("perfect.txt", "imperfect.txt", "broken.txt"):
        target = tmp_path / name
        target.write_text(f"contents of {name}", encoding="utf-8")
        corpus[name] = str(target)
    return corpus


def _engine_from_map(mapping: dict[str, str]):
    """Build an engine callable that returns text by path basename."""

    def engine(path: str) -> str:
        return mapping[Path(path).name]

    return engine


def test_perfect_and_imperfect_samples_have_aggregate_mean(tmp_path: Path) -> None:
    corpus = _make_corpus(tmp_path)
    samples = [
        EvalSample(id="perfect", path=corpus["perfect.txt"], ground_truth_text="hello world"),
        EvalSample(id="imperfect", path=corpus["imperfect.txt"], ground_truth_text="hello world"),
    ]
    engine = _engine_from_map(
        {
            "perfect.txt": "hello world",   # exact match
            "imperfect.txt": "helo world",  # one deletion -> CER 1/11, WER 1/2
        }
    )

    report = run_benchmark(samples, engine)

    assert [s["id"] for s in report["samples"]] == ["perfect", "imperfect"]

    perfect, imperfect = report["samples"]
    assert perfect["cer"] == pytest.approx(0.0)
    assert perfect["wer"] == pytest.approx(0.0)
    assert 0.0 < imperfect["cer"] < 1.0
    assert imperfect["wer"] == pytest.approx(0.5)

    aggregate = report["aggregate"]
    assert aggregate["count"] == 2
    expected_cer = (perfect["cer"] + imperfect["cer"]) / 2
    expected_wer = (perfect["wer"] + imperfect["wer"]) / 2
    assert aggregate["mean_cer"] == pytest.approx(expected_cer)
    assert aggregate["mean_wer"] == pytest.approx(expected_wer)


def test_failing_sample_is_recorded_and_excluded_from_aggregate(tmp_path: Path) -> None:
    corpus = _make_corpus(tmp_path)
    samples = [
        EvalSample(id="ok", path=corpus["perfect.txt"], ground_truth_text="hello world"),
        EvalSample(id="boom", path=corpus["broken.txt"], ground_truth_text="hello world"),
    ]

    def engine(path: str) -> str:
        if Path(path).name == "broken.txt":
            raise RuntimeError("engine exploded")
        return "hello world"

    report = run_benchmark(samples, engine)

    by_id = {s["id"]: s for s in report["samples"]}
    assert by_id["boom"]["cer"] is None
    assert by_id["boom"]["wer"] is None
    assert "engine exploded" in by_id["boom"]["error"]
    assert by_id["ok"]["cer"] == pytest.approx(0.0)

    # The failing sample must not count toward the aggregate or crash the run.
    assert report["aggregate"]["count"] == 1
    assert report["aggregate"]["mean_cer"] == pytest.approx(0.0)


def test_load_manifest_json_array_resolves_relative_paths(tmp_path: Path) -> None:
    corpus = _make_corpus(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "samples": [
                    {"id": "a", "path": "perfect.txt", "ground_truth_text": "hello"},
                    {"id": "b", "path": corpus["imperfect.txt"], "ground_truth_text": "world"},
                ]
            }
        ),
        encoding="utf-8",
    )

    samples = load_manifest(manifest)

    assert len(samples) == 2
    assert samples[0].id == "a"
    # Relative path is resolved against the manifest directory.
    assert Path(samples[0].path) == (tmp_path / "perfect.txt").resolve()
    assert Path(samples[1].path) == Path(corpus["imperfect.txt"]).resolve()


def test_load_manifest_jsonl(tmp_path: Path) -> None:
    lines = [
        json.dumps({"id": "one", "path": "perfect.txt", "ground_truth_text": "a"}),
        json.dumps({"id": "two", "path": "imperfect.txt", "ground_truth_text": "b"}),
    ]
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    samples = load_manifest(manifest)

    assert [s.id for s in samples] == ["one", "two"]
    assert all(Path(s.path).is_absolute() for s in samples)


def test_engine_mapping_result_is_coerced(tmp_path: Path) -> None:
    corpus = _make_corpus(tmp_path)
    sample = EvalSample(id="m", path=corpus["perfect.txt"], ground_truth_text="hello world")

    def engine(path: str) -> dict[str, str]:
        return {"text": "hello world"}

    result = evaluate_sample(sample, engine)

    assert result["cer"] == pytest.approx(0.0)
    assert result["wer"] == pytest.approx(0.0)


def test_empty_reference_is_handled() -> None:
    """An empty ground truth must not divide by zero."""
    sample = EvalSample(id="empty", path="/does/not/matter.txt", ground_truth_text="")

    result = evaluate_sample(sample, lambda _p: "")

    assert result["cer"] == pytest.approx(0.0)
    assert result["wer"] == pytest.approx(0.0)
