"""Depth tests for the cli-eval area (CLI + eval modules).

Covers edge cases the first pass missed:

* Empty inputs across CLI commands and eval functions.
* Unicode and Vietnamese text (filenames, ground truth, manifest content).
* Error handling edge cases (malformed manifests, bad engine returns).
* Feature-flag off path (eval runner stays offline-safe).
* Error envelope shape where applicable (CLI uses stderr, not JSON envelope).
* Workspace isolation where applicable (CLI is local, eval is offline).

All tests run offline — no network, no LLM, no OPENDOC_LLM_PROVIDER needed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from opendoc_ai.cli import main
from opendoc_ai.eval.runner import (
    EvalSample,
    evaluate_sample,
    load_manifest,
    run_benchmark,
)
from opendoc_ai.eval.metrics import char_error_rate, word_error_rate
from opendoc_ai.eval.fields import field_scores, normalize_value
from opendoc_ai.eval.groundedness import grounded, hallucination_rate


# ---------------------------------------------------------------------------
# CLI — empty inputs
# ---------------------------------------------------------------------------


class TestCliEmptyInputs:
    """CLI commands must handle empty/missing inputs gracefully."""

    def test_validate_empty_file_returns_two(self, tmp_path, capsys):
        """An empty file fails validation (not a valid PDF)."""
        empty = tmp_path / "empty.pdf"
        empty.write_bytes(b"")
        code = main(["validate", str(empty)])
        assert code == 2
        err = capsys.readouterr().err
        assert "UNSUPPORTED_FORMAT" in err or "ValidationError" in err

    def test_info_empty_file_returns_two(self, tmp_path, capsys):
        """An empty file fails info (not a valid PDF)."""
        empty = tmp_path / "empty.pdf"
        empty.write_bytes(b"")
        code = main(["info", str(empty)])
        assert code == 2
        err = capsys.readouterr().err
        assert "ValidationError" in err or "UNSUPPORTED_FORMAT" in err

    def test_batch_with_glob_no_match_returns_two(self, tmp_path, capsys):
        """A glob pattern matching nothing returns exit code 2."""
        code = main(["batch", str(tmp_path / "*.pdf"), "--out", str(tmp_path / "out")])
        assert code == 2
        assert "no PDF files found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# CLI — unicode/vietnamese filenames
# ---------------------------------------------------------------------------


class TestCliUnicodeFilenames:
    """CLI must handle unicode filenames without crashing."""

    def test_validate_unicode_filename(self, tmp_path, capsys):
        """A file with Vietnamese characters in the name is handled."""
        vi_file = tmp_path / "hóa_đơn_tiếng_việt.pdf"
        vi_file.write_bytes(b"%PDF-1.4\nfake pdf content")
        code = main(["validate", str(vi_file)])
        # Will fail validation (not a real PDF), but must not crash
        assert code in (0, 2)

    def test_info_unicode_filename(self, tmp_path, capsys):
        """A file with Vietnamese characters in the name is handled."""
        vi_file = tmp_path / "tài_liiệu.pdf"
        vi_file.write_bytes(b"%PDF-1.4\nfake pdf content")
        code = main(["info", str(vi_file)])
        # Will fail validation (not a real PDF), but must not crash
        assert code in (0, 2)


# ---------------------------------------------------------------------------
# CLI — error output format (stderr, not JSON envelope)
# ---------------------------------------------------------------------------


class TestCliErrorFormat:
    """CLI errors go to stderr with human-readable messages."""

    def test_missing_file_error_on_stderr(self, tmp_path, capsys):
        """Missing file error is on stderr, not stdout."""
        code = main(["validate", str(tmp_path / "missing.pdf")])
        assert code == 2
        out, err = capsys.readouterr()
        assert "file not found" in err
        assert out == ""  # nothing on stdout

    def test_invalid_pdf_error_on_stderr(self, tmp_path, capsys):
        """Invalid PDF error is on stderr."""
        bad = tmp_path / "bad.pdf"
        bad.write_text("not a pdf", encoding="utf-8")
        code = main(["validate", str(bad)])
        assert code == 2
        out, err = capsys.readouterr()
        assert "ValidationError" in err
        assert out == ""


# ---------------------------------------------------------------------------
# Eval runner — empty inputs
# ---------------------------------------------------------------------------


class TestEvalRunnerEmptyInputs:
    """Eval runner must handle empty inputs without crashing."""

    def test_empty_manifest_returns_empty_report(self, tmp_path):
        """An empty manifest produces an empty report."""
        manifest = tmp_path / "empty.json"
        manifest.write_text("[]", encoding="utf-8")
        samples = load_manifest(manifest)
        assert samples == []

        report = run_benchmark(samples, lambda _p: "")
        assert report["samples"] == []
        assert report["aggregate"]["count"] == 0
        assert report["aggregate"]["mean_cer"] == 0.0
        assert report["aggregate"]["mean_wer"] == 0.0

    def test_empty_manifest_jsonl(self, tmp_path):
        """An empty JSONL manifest produces an empty list."""
        manifest = tmp_path / "empty.jsonl"
        manifest.write_text("", encoding="utf-8")
        samples = load_manifest(manifest)
        assert samples == []

    def test_empty_ground_truth_and_hypothesis(self):
        """Both empty strings produce zero error rates."""
        sample = EvalSample(id="both_empty", path="/x.txt", ground_truth_text="")
        result = evaluate_sample(sample, lambda _p: "")
        assert result["cer"] == pytest.approx(0.0)
        assert result["wer"] == pytest.approx(0.0)

    def test_empty_ground_truth_nonempty_hypothesis(self):
        """Empty reference with non-empty hypothesis is hallucination-like."""
        sample = EvalSample(id="empty_ref", path="/x.txt", ground_truth_text="")
        result = evaluate_sample(sample, lambda _p: "some text")
        # CER and WER should be positive (or 1.0 for empty ref)
        assert result["cer"] is not None
        assert result["wer"] is not None


# ---------------------------------------------------------------------------
# Eval runner — unicode/vietnamese text
# ---------------------------------------------------------------------------


class TestEvalRunnerUnicode:
    """Eval runner must handle unicode text correctly."""

    def test_vietnamese_ground_truth(self, tmp_path):
        """Vietnamese text in ground truth is handled."""
        doc = tmp_path / "vi.txt"
        doc.write_text("nội dung tiếng việt", encoding="utf-8")
        sample = EvalSample(
            id="vi",
            path=str(doc),
            ground_truth_text="nội dung tiếng việt",
        )
        result = evaluate_sample(sample, lambda _p: "nội dung tiếng việt")
        assert result["cer"] == pytest.approx(0.0)
        assert result["wer"] == pytest.approx(0.0)

    def test_vietnamese_with_diacritics_mismatch(self, tmp_path):
        """Vietnamese text with diacritic differences is measured."""
        doc = tmp_path / "vi2.txt"
        doc.write_text("fake", encoding="utf-8")
        sample = EvalSample(
            id="vi_diacritic",
            path=str(doc),
            ground_truth_text="Tổng cộng",
        )
        # Missing diacritics in hypothesis
        result = evaluate_sample(sample, lambda _p: "Tong cong")
        assert result["cer"] > 0.0
        assert result["wer"] > 0.0

    def test_unicode_combining_characters(self, tmp_path):
        """Unicode combining characters are handled."""
        doc = tmp_path / "combining.txt"
        doc.write_text("é" + " " + "v" + "i" + "e" + "t" + "n" + "a" + "m", encoding="utf-8")
        # é as e + combining acute
        sample = EvalSample(
            id="combining",
            path=str(doc),
            ground_truth_text="é vietnam",
        )
        result = evaluate_sample(sample, lambda _p: "é vietnam")
        # Precomposed vs decomposed may differ in CER
        assert result["cer"] is not None

    def test_emoji_in_text(self, tmp_path):
        """Emoji in text does not crash."""
        doc = tmp_path / "emoji.txt"
        doc.write_text("document 📄 content", encoding="utf-8")
        sample = EvalSample(
            id="emoji",
            path=str(doc),
            ground_truth_text="document 📄 content",
        )
        result = evaluate_sample(sample, lambda _p: "document 📄 content")
        assert result["cer"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Eval runner — malformed manifests
# ---------------------------------------------------------------------------


class TestEvalRunnerMalformedManifests:
    """Eval runner must reject malformed manifests with clear errors."""

    def test_manifest_missing_required_keys(self, tmp_path):
        """A manifest missing required keys raises ValueError."""
        manifest = tmp_path / "bad.json"
        manifest.write_text(json.dumps([{"id": "a", "path": "x.txt"}]), encoding="utf-8")
        with pytest.raises(ValueError, match="missing keys"):
            load_manifest(manifest)

    def test_manifest_non_string_ground_truth(self, tmp_path):
        """A manifest with non-string ground_truth_text raises ValueError."""
        manifest = tmp_path / "bad2.json"
        manifest.write_text(
            json.dumps([{"id": "a", "path": "x.txt", "ground_truth_text": 123}]),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="must be a string"):
            load_manifest(manifest)

    def test_manifest_invalid_json(self, tmp_path):
        """Invalid JSON raises an error."""
        manifest = tmp_path / "invalid.json"
        manifest.write_text("{not valid json", encoding="utf-8")
        with pytest.raises(json.JSONDecodeError):
            load_manifest(manifest)

    def test_manifest_non_object_sample(self, tmp_path):
        """A manifest with a non-object sample raises ValueError."""
        manifest = tmp_path / "nonobj.json"
        manifest.write_text(json.dumps(["not an object"]), encoding="utf-8")
        with pytest.raises(ValueError, match="must be an object"):
            load_manifest(manifest)


# ---------------------------------------------------------------------------
# Eval runner — engine error handling
# ---------------------------------------------------------------------------


class TestEvalRunnerEngineErrors:
    """Eval runner must handle engine errors gracefully."""

    def test_engine_returns_none(self, tmp_path):
        """An engine returning None raises TypeError."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        sample = EvalSample(id="none", path=str(doc), ground_truth_text="x")
        result = evaluate_sample(sample, lambda _p: None)
        # Should be caught and recorded as error
        assert result["cer"] is None
        assert result["wer"] is None
        assert "error" in result

    def test_engine_returns_int(self, tmp_path):
        """An engine returning an int raises TypeError."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        sample = EvalSample(id="int", path=str(doc), ground_truth_text="x")
        result = evaluate_sample(sample, lambda _p: 42)
        assert result["cer"] is None
        assert "error" in result

    def test_engine_returns_dict_without_text(self, tmp_path):
        """An engine returning a dict without text field raises TypeError."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        sample = EvalSample(id="bad_dict", path=str(doc), ground_truth_text="x")
        result = evaluate_sample(sample, lambda _p: {"foo": "bar"})
        assert result["cer"] is None
        assert "error" in result

    def test_engine_returns_bytes(self, tmp_path):
        """An engine returning bytes is coerced to string."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        sample = EvalSample(id="bytes", path=str(doc), ground_truth_text="hello")
        result = evaluate_sample(sample, lambda _p: b"hello")
        assert result["cer"] == pytest.approx(0.0)

    def test_engine_returns_dict_with_text(self, tmp_path):
        """An engine returning a dict with text field is coerced."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        sample = EvalSample(id="dict_text", path=str(doc), ground_truth_text="hello")
        result = evaluate_sample(sample, lambda _p: {"text": "hello"})
        assert result["cer"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Eval metrics — edge cases
# ---------------------------------------------------------------------------


class TestEvalMetricsEdgeCases:
    """Metrics functions handle edge cases."""

    def test_cer_unicode_strings(self):
        """CER works with unicode strings."""
        assert char_error_rate("tiếng việt", "tiếng việt") == pytest.approx(0.0)
        assert char_error_rate("tiếng việt", "tieng viet") > 0.0

    def test_wer_unicode_strings(self):
        """WER works with unicode strings."""
        assert word_error_rate("tài liệu tiếng việt", "tài liệu tiếng việt") == pytest.approx(0.0)
        assert word_error_rate("tài liệu tiếng việt", "tai lieu tieng viet") > 0.0

    def test_cer_empty_both(self):
        """CER of two empty strings is zero."""
        assert char_error_rate("", "") == pytest.approx(0.0)

    def test_wer_empty_both(self):
        """WER of two empty strings is zero."""
        assert word_error_rate("", "") == pytest.approx(0.0)

    def test_cer_whitespace_only(self):
        """CER handles whitespace-only strings."""
        assert char_error_rate("   ", "   ") == pytest.approx(0.0)
        assert char_error_rate("   ", "") > 0.0


# ---------------------------------------------------------------------------
# Eval fields — unicode/vietnamese edge cases
# ---------------------------------------------------------------------------


class TestEvalFieldsUnicode:
    """Field evaluation handles unicode/vietnamese correctly."""

    def test_normalize_vietnamese_diacritics(self):
        """Vietnamese diacritics are normalized."""
        assert normalize_value("Tổng cộng") == normalize_value("Tong cong")
        assert normalize_value("Việt Nam") == normalize_value("Viet Nam")

    def test_normalize_currency_vietnamese(self):
        """Vietnamese currency formats are normalized."""
        assert normalize_value("1.000.000₫") == normalize_value("1000000")
        assert normalize_value("1,000,000 VND") == normalize_value("1000000")

    def test_field_scores_unicode_values(self):
        """Field scores work with unicode values."""
        pred = {"address": "123 Đường Nguyễn Huệ, Quận 1"}
        gold = {"address": "123 Duong Nguyen Hue, Quan 1"}
        scores = field_scores(pred, gold)
        assert "fields" in scores
        assert "address" in scores["fields"]
        assert scores["micro"]["precision"] == pytest.approx(1.0)
        assert scores["micro"]["recall"] == pytest.approx(1.0)

    def test_field_scores_empty_pred_and_gold(self):
        """Empty pred and gold produce zero scores."""
        scores = field_scores({}, {})
        assert scores["micro"]["precision"] == pytest.approx(0.0)
        assert scores["micro"]["recall"] == pytest.approx(0.0)
        assert scores["micro"]["f1"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Eval groundedness — unicode edge cases
# ---------------------------------------------------------------------------


class TestEvalGroundednessUnicode:
    """Groundedness checks handle unicode correctly."""

    def test_grounded_vietnamese_text(self):
        """Vietnamese text is grounded correctly."""
        assert grounded("Tổng cộng", ["hóa đơn có Tổng cộng 100₫"])
        assert grounded("Việt Nam", ["nước Việt Nam tươi đẹp"])

    def test_grounded_case_insensitive_unicode(self):
        """Groundedness is case-insensitive with unicode."""
        assert grounded("TỔNG CỘNG", ["hóa đơn có tổng cộng 100₫"])

    def test_hallucination_rate_unicode(self):
        """Hallucination rate works with unicode."""
        fields = {"address": "Đường Nguyễn Huệ"}
        evidence = ["hóa đơn tại Đường Nguyễn Huệ"]
        rate = hallucination_rate(fields, evidence)
        assert 0.0 <= rate <= 1.0


# ---------------------------------------------------------------------------
# Feature-flag off path — eval stays offline-safe
# ---------------------------------------------------------------------------


class TestEvalOfflineSafe:
    """Eval modules stay offline-safe without OPENDOC_LLM_PROVIDER."""

    def test_eval_runner_no_network(self, monkeypatch):
        """Eval runner does not require OPENDOC_LLM_PROVIDER."""
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        # Should work fine
        sample = EvalSample(id="x", path="/x.txt", ground_truth_text="hello")
        result = evaluate_sample(sample, lambda _p: "hello")
        assert result["cer"] == pytest.approx(0.0)

    def test_eval_metrics_no_network(self, monkeypatch):
        """Eval metrics do not require OPENDOC_LLM_PROVIDER."""
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        assert char_error_rate("a", "a") == pytest.approx(0.0)
        assert word_error_rate("a b", "a b") == pytest.approx(0.0)

    def test_eval_fields_no_network(self, monkeypatch):
        """Eval fields do not require OPENDOC_LLM_PROVIDER."""
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        scores = field_scores({"a": "1"}, {"a": "1"})
        assert "micro" in scores
        assert "macro" in scores

    def test_eval_groundedness_no_network(self, monkeypatch):
        """Eval groundedness does not require OPENDOC_LLM_PROVIDER."""
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)
        assert grounded("x", ["x is here"])


# ---------------------------------------------------------------------------
# Eval runner — run_benchmark edge cases
# ---------------------------------------------------------------------------


class TestRunBenchmarkEdgeCases:
    """run_benchmark handles edge cases."""

    def test_run_benchmark_with_mapping_samples(self, tmp_path):
        """run_benchmark accepts mapping samples, not just EvalSample."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        samples = [{"id": "a", "path": str(doc), "ground_truth_text": "hello"}]
        report = run_benchmark(samples, lambda _p: "hello")
        assert len(report["samples"]) == 1
        assert report["samples"][0]["cer"] == pytest.approx(0.0)

    def test_run_benchmark_non_callable_engine_raises(self):
        """run_benchmark raises TypeError if engine is not callable."""
        with pytest.raises(TypeError, match="engine must be callable"):
            run_benchmark([], "not callable")

    def test_run_benchmark_mixed_sample_types(self, tmp_path):
        """run_benchmark handles mixed EvalSample and mapping samples."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        samples = [
            EvalSample(id="a", path=str(doc), ground_truth_text="hello"),
            {"id": "b", "path": str(doc), "ground_truth_text": "world"},
        ]
        report = run_benchmark(samples, lambda _p: "hello")
        assert len(report["samples"]) == 2

    def test_run_benchmark_invalid_sample_type_raises(self, tmp_path):
        """run_benchmark raises ValueError for invalid sample types."""
        with pytest.raises(ValueError, match="must be EvalSample or mapping"):
            run_benchmark(["not a sample"], lambda _p: "x")


# ---------------------------------------------------------------------------
# Load manifest — edge cases
# ---------------------------------------------------------------------------


class TestLoadManifestEdgeCases:
    """load_manifest handles edge cases."""

    def test_load_manifest_single_object(self, tmp_path):
        """A single JSON object (not array) is treated as one sample."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        manifest = tmp_path / "single.json"
        manifest.write_text(
            json.dumps({"id": "a", "path": str(doc), "ground_truth_text": "hello"}),
            encoding="utf-8",
        )
        samples = load_manifest(manifest)
        assert len(samples) == 1
        assert samples[0].id == "a"

    def test_load_manifest_object_with_samples_key(self, tmp_path):
        """An object with 'samples' key is unwrapped."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        manifest = tmp_path / "wrapped.json"
        manifest.write_text(
            json.dumps(
                {
                    "samples": [
                        {"id": "a", "path": str(doc), "ground_truth_text": "hello"}
                    ]
                }
            ),
            encoding="utf-8",
        )
        samples = load_manifest(manifest)
        assert len(samples) == 1

    def test_load_manifest_relative_path_resolved(self, tmp_path):
        """Relative paths are resolved against manifest directory."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        manifest = tmp_path / "rel.json"
        manifest.write_text(
            json.dumps([{"id": "a", "path": "x.txt", "ground_truth_text": "hello"}]),
            encoding="utf-8",
        )
        samples = load_manifest(manifest)
        assert Path(samples[0].path).is_absolute()
        assert Path(samples[0].path) == doc.resolve()

    def test_load_manifest_sequence_input(self, tmp_path):
        """load_manifest accepts a sequence of mappings."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        samples = load_manifest(
            [{"id": "a", "path": str(doc), "ground_truth_text": "hello"}]
        )
        assert len(samples) == 1

    def test_load_manifest_mapping_input_raises(self):
        """load_manifest rejects a bare mapping (not sequence)."""
        with pytest.raises(ValueError, match="must be a manifest path or a sequence"):
            load_manifest({"id": "a", "path": "x.txt", "ground_truth_text": "hello"})


# ---------------------------------------------------------------------------
# CLI — no workspace/authz (local tool)
# ---------------------------------------------------------------------------


class TestCliNoAuthz:
    """CLI is a local tool — no workspace or authz required."""

    def test_cli_does_not_require_workspace(self, tmp_path, capsys):
        """CLI commands work without workspace context."""
        # Just verify it doesn't crash or ask for workspace
        code = main(["validate", str(tmp_path / "missing.pdf")])
        assert code == 2
        assert "file not found" in capsys.readouterr().err

    def test_cli_does_not_require_api_key(self, tmp_path, monkeypatch, capsys):
        """CLI commands work without OPENDOC_API_KEY."""
        monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
        code = main(["validate", str(tmp_path / "missing.pdf")])
        assert code == 2


# ---------------------------------------------------------------------------
# Eval runner — aggregate computation edge cases
# ---------------------------------------------------------------------------


class TestEvalRunnerAggregate:
    """Aggregate computation handles edge cases."""

    def test_aggregate_excludes_failures(self, tmp_path):
        """Failed samples are excluded from aggregate."""
        ok_doc = tmp_path / "ok.txt"
        ok_doc.write_text("x", encoding="utf-8")
        fail_doc = tmp_path / "fail.txt"
        fail_doc.write_text("x", encoding="utf-8")
        samples = [
            EvalSample(id="ok", path=str(ok_doc), ground_truth_text="hello"),
            EvalSample(id="fail", path=str(fail_doc), ground_truth_text="world"),
        ]

        def engine(path):
            if "fail" in Path(path).name:
                raise RuntimeError("boom")
            return "hello"

        report = run_benchmark(samples, engine)
        assert report["aggregate"]["count"] == 1
        assert report["aggregate"]["mean_cer"] == pytest.approx(0.0)

    def test_aggregate_all_failures(self, tmp_path):
        """All failures produce zero aggregate."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        samples = [
            EvalSample(id="a", path=str(doc), ground_truth_text="hello"),
            EvalSample(id="b", path=str(doc), ground_truth_text="world"),
        ]

        def engine(path):
            raise RuntimeError("boom")

        report = run_benchmark(samples, engine)
        assert report["aggregate"]["count"] == 0
        assert report["aggregate"]["mean_cer"] == 0.0
        assert report["aggregate"]["mean_wer"] == 0.0

    def test_aggregate_single_sample(self, tmp_path):
        """Single sample aggregate is just that sample's metrics."""
        doc = tmp_path / "x.txt"
        doc.write_text("x", encoding="utf-8")
        samples = [EvalSample(id="a", path=str(doc), ground_truth_text="hello")]
        report = run_benchmark(samples, lambda _p: "hello")
        assert report["aggregate"]["count"] == 1
        assert report["aggregate"]["mean_cer"] == pytest.approx(0.0)
