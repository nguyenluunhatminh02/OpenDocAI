"""Tests for the §15.5 error report builder (eval/error_report.py).

Covers taxonomy bucket coverage, CER/WER threshold classification, warning
code mapping, engine-error handling, explicit failure_class precedence, the
Markdown renderer, and input validation.  Pure-function tests only — no I/O.
"""

from __future__ import annotations

import pytest

from opendoc_ai.eval.error_report import (
    CER_FAIL_THRESHOLD,
    FAILURE_CLASS_ALIASES,
    FAILURE_TAXONOMY,
    HALLUCINATION_RATIO,
    WARNING_CODE_TO_BUCKET,
    build_error_report,
    render_markdown,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

PLAN_BUCKETS = [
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
]


def _report(results, **kwargs):
    kwargs.setdefault("engine", "tesseract-5")
    kwargs.setdefault("dataset_version", "v1.0")
    kwargs.setdefault("timings", {"total_ms": 1200.5})
    return build_error_report(results, **kwargs)


# ---------------------------------------------------------------------------
# Taxonomy shape
# ---------------------------------------------------------------------------


class TestTaxonomyShape:
    def test_taxonomy_matches_plan_15_5(self):
        """The ten buckets are exactly those listed in plan §15.5."""
        assert list(FAILURE_TAXONOMY) == PLAN_BUCKETS
        assert len(FAILURE_TAXONOMY) == 10

    def test_all_buckets_present_in_counts(self):
        report = _report([{"id": "a", "cer": 0.0, "wer": 0.0}])
        counts = report["failure_taxonomy"]["counts"]
        for bucket in FAILURE_TAXONOMY:
            assert bucket in counts
        assert counts["ok"] == 1
        assert report["failure_taxonomy"]["failed"] == 0
        assert report["sample_count"] == 1

    def test_report_is_json_serialisable(self):
        import json

        report = _report(
            [
                {"id": "a", "cer": 0.0, "wer": 0.0},
                {"id": "b", "cer": None, "wer": None, "error": "boom"},
            ]
        )
        assert json.loads(json.dumps(report))["sample_count"] == 2


# ---------------------------------------------------------------------------
# Classification: CER/WER thresholds
# ---------------------------------------------------------------------------


class TestThresholdClassification:
    def test_clean_sample_is_ok(self):
        report = _report([{"id": "a", "cer": 0.001, "wer": 0.0}])
        assert report["failure_taxonomy"]["counts"]["ok"] == 1
        assert report["samples"][0]["failure_class"] == "ok"
        assert report["samples"][0]["buckets"] == []

    def test_high_cer_is_wrong_char_diacritic(self):
        report = _report([{"id": "a", "cer": 0.12, "wer": 0.2}])
        counts = report["failure_taxonomy"]["counts"]
        assert counts["wrong_char_diacritic"] == 1
        assert counts["ok"] == 0
        assert report["samples"][0]["failure_class"] == "wrong_char_diacritic"

    def test_cer_exactly_at_threshold_fails(self):
        report = _report([{"id": "a", "cer": CER_FAIL_THRESHOLD, "wer": 0.0}])
        assert report["failure_taxonomy"]["counts"]["wrong_char_diacritic"] == 1

    def test_cer_just_below_threshold_is_ok(self):
        report = _report([{"id": "a", "cer": CER_FAIL_THRESHOLD - 1e-9, "wer": 0.0}])
        assert report["failure_taxonomy"]["counts"]["ok"] == 1

    def test_empty_hypothesis_missing_text(self):
        report = _report(
            [{"id": "a", "cer": 1.0, "wer": 1.0, "ref_chars": 300, "hyp_chars": 0}]
        )
        assert report["failure_taxonomy"]["counts"]["missing_text"] == 1
        assert report["samples"][0]["buckets"] == ["missing_text"]

    def test_hypothesis_text_empty_string_missing_text(self):
        report = _report(
            [
                {
                    "id": "a",
                    "cer": 1.0,
                    "wer": 1.0,
                    "ref_text": "Hóa đơn bán hàng",
                    "hyp_text": "   ",
                }
            ]
        )
        assert report["failure_taxonomy"]["counts"]["missing_text"] == 1

    def test_empty_reference_with_output_is_hallucination(self):
        report = _report(
            [{"id": "a", "cer": 1.0, "wer": 1.0, "ref_chars": 0, "hyp_chars": 80}]
        )
        assert report["failure_taxonomy"]["counts"]["hallucination"] == 1

    def test_long_hypothesis_is_hallucination(self):
        # 3.5x the reference length exceeds the ratio guard.
        report = _report(
            [{"id": "a", "cer": 0.4, "wer": 0.5, "ref_chars": 100, "hyp_chars": 350}]
        )
        assert report["failure_taxonomy"]["counts"]["hallucination"] == 1
        # Boundary: exactly at the ratio is not yet hallucination.
        report2 = _report(
            [
                {
                    "id": "b",
                    "cer": 0.01,
                    "wer": 0.0,
                    "ref_chars": 100,
                    "hyp_chars": int(HALLUCINATION_RATIO * 100),
                }
            ]
        )
        assert report2["failure_taxonomy"]["counts"]["hallucination"] == 0

    def test_hallucination_via_text_fields(self):
        report = _report(
            [
                {
                    "id": "a",
                    "cer": 0.9,
                    "wer": 0.9,
                    "ref_text": "Tổng cộng: 100.000 VNĐ",
                    "hyp_text": "Tổng cộng: 100.000 VNĐ " + "bịa thêm " * 40,
                }
            ]
        )
        assert report["failure_taxonomy"]["counts"]["hallucination"] == 1


# ---------------------------------------------------------------------------
# Classification: engine errors
# ---------------------------------------------------------------------------


class TestEngineErrors:
    def test_error_key_is_page_failure_only(self):
        report = _report(
            [
                {
                    "id": "a",
                    "cer": None,
                    "wer": None,
                    "error": "RuntimeError: OCR crashed",
                    "warnings": ["DUPLICATE_TEXT_SUSPECTED"],
                }
            ]
        )
        entry = report["samples"][0]
        assert entry["buckets"] == ["page_failure"]
        assert entry["failure_class"] == "page_failure"
        assert entry["error"] == "RuntimeError: OCR crashed"
        assert report["failure_taxonomy"]["counts"]["page_failure"] == 1

    def test_status_error_is_page_failure(self):
        report = _report([{"id": "a", "cer": 0.0, "wer": 0.0, "status": "error"}])
        assert report["samples"][0]["failure_class"] == "page_failure"

    def test_none_cer_without_error_is_page_failure(self):
        report = _report([{"id": "a", "cer": None, "wer": None}])
        assert report["failure_taxonomy"]["counts"]["page_failure"] == 1


# ---------------------------------------------------------------------------
# Classification: warning codes
# ---------------------------------------------------------------------------


class TestWarningCodes:
    @pytest.mark.parametrize(
        ("code", "bucket"),
        sorted(WARNING_CODE_TO_BUCKET.items()),
    )
    def test_every_mapped_code_buckets(self, code, bucket):
        report = _report(
            [{"id": "a", "cer": 0.0, "wer": 0.0, "warnings": [code]}]
        )
        assert report["samples"][0]["buckets"] == [bucket]

    def test_warning_codes_accept_mapping_form(self):
        report = _report(
            [
                {
                    "id": "a",
                    "cer": 0.0,
                    "wer": 0.0,
                    "warnings": [{"code": "DUPLICATE_TEXT_SUSPECTED"}],
                }
            ]
        )
        assert report["samples"][0]["buckets"] == ["duplicate_text"]
        assert report["samples"][0]["warnings"] == ["DUPLICATE_TEXT_SUSPECTED"]

    def test_warning_codes_accept_object_form(self):
        class FakeWarning:
            code = "READING_ORDER_AMBIGUOUS"

        report = _report(
            [{"id": "a", "cer": 0.0, "wer": 0.0, "warnings": [FakeWarning()]}]
        )
        assert report["samples"][0]["buckets"] == ["wrong_reading_order"]

    def test_unmapped_warning_does_not_fail_sample(self):
        # OCR_LOW_CONFIDENCE is advisory: it must not create a bucket.
        report = _report(
            [{"id": "a", "cer": 0.001, "wer": 0.0, "warnings": ["OCR_LOW_CONFIDENCE"]}]
        )
        assert report["failure_taxonomy"]["counts"]["ok"] == 1
        assert report["samples"][0]["buckets"] == []

    def test_warning_plus_high_cer_multi_bucket(self):
        report = _report(
            [
                {
                    "id": "a",
                    "cer": 0.2,
                    "wer": 0.3,
                    "warnings": ["DUPLICATE_TEXT_SUSPECTED", "TABLE_STRUCTURE_UNCERTAIN"],
                }
            ]
        )
        entry = report["samples"][0]
        assert entry["buckets"] == ["wrong_char_diacritic", "duplicate_text", "table_cell_error"]
        counts = report["failure_taxonomy"]["counts"]
        assert counts["wrong_char_diacritic"] == 1
        assert counts["duplicate_text"] == 1
        assert counts["table_cell_error"] == 1
        assert counts["ok"] == 0

    def test_sample_ids_grouped_by_bucket(self):
        report = _report(
            [
                {"id": "a", "cer": 0.0, "wer": 0.0, "warnings": ["EMPTY_PAGE"]},
                {"id": "b", "cer": 0.3, "wer": 0.3},
                {"id": "c", "cer": 0.0, "wer": 0.0},
            ]
        )
        grouped = report["failure_taxonomy"]["sample_ids"]
        assert grouped["missing_text"] == ["a"]
        assert grouped["wrong_char_diacritic"] == ["b"]
        assert "c" not in grouped


# ---------------------------------------------------------------------------
# Classification: explicit failure_class
# ---------------------------------------------------------------------------


class TestExplicitFailureClass:
    def test_explicit_class_wins_over_thresholds(self):
        # Low CER, but the caller says the sample is a hallucination.
        report = _report([{"id": "a", "cer": 0.01, "wer": 0.0, "failure_class": "hallucination"}])
        assert report["samples"][0]["failure_class"] == "hallucination"

    @pytest.mark.parametrize(
        ("alias", "expected"),
        sorted(FAILURE_CLASS_ALIASES.items()),
    )
    def test_aliases_map_to_plan_names(self, alias, expected):
        report = _report(
            [{"id": "a", "cer": 0.0, "wer": 0.0, "failure_class": alias}]
        )
        assert report["samples"][0]["failure_class"] == expected
        assert expected in FAILURE_TAXONOMY

    def test_ok_class_falls_back_to_thresholds(self):
        report = _report([{"id": "a", "cer": 0.4, "wer": 0.5, "failure_class": "ok"}])
        assert report["samples"][0]["failure_class"] == "wrong_char_diacritic"

    def test_unknown_class_falls_back_to_thresholds(self):
        report = _report([{"id": "a", "cer": 0.001, "wer": 0.0, "failure_class": "??? "}])
        assert report["samples"][0]["failure_class"] == "ok"


# ---------------------------------------------------------------------------
# build_error_report: metadata & validation
# ---------------------------------------------------------------------------


class TestBuildErrorReportMetadata:
    def test_metadata_passthrough(self):
        hardware = {"cpu_model": "i7", "cuda_available": False}
        timings = {"total_ms": 1200.5, "peak_rss_mb": 22.3}
        report = _report(
            [{"id": "a", "cer": 0.0, "wer": 0.0}],
            engine="paddleocr-pp-ocrv6 2.9",
            dataset_version={"name": "opendoc-synthetic-vi", "sha256": "abc123"},
            hardware=hardware,
            timings=timings,
        )
        assert report["engine"] == "paddleocr-pp-ocrv6 2.9"
        assert report["dataset_version"]["sha256"] == "abc123"
        assert report["hardware"] == hardware
        assert report["timings"] == timings
        assert report["schema_version"] == "1.0"

    def test_hardware_defaults_to_empty_dict(self):
        report = _report([{"id": "a", "cer": 0.0, "wer": 0.0}])
        assert report["hardware"] == {}

    def test_input_not_mutated(self):
        hardware = {"cpu_count": 8}
        results = [{"id": "a", "cer": 0.0, "wer": 0.0, "warnings": ["EMPTY_PAGE"]}]
        _report(results, hardware=hardware)
        assert hardware == {"cpu_count": 8}
        assert results == [{"id": "a", "cer": 0.0, "wer": 0.0, "warnings": ["EMPTY_PAGE"]}]

    def test_thresholds_recorded(self):
        report = _report([{"id": "a", "cer": 0.0, "wer": 0.0}])
        assert report["thresholds"]["cer_fail"] == CER_FAIL_THRESHOLD
        assert report["thresholds"]["hallucination_ratio"] == HALLUCINATION_RATIO

    def test_empty_results(self):
        report = _report([])
        assert report["sample_count"] == 0
        assert report["failure_taxonomy"]["failed"] == 0
        assert report["failure_taxonomy"]["counts"]["ok"] == 0
        assert report["samples"] == []

    def test_sample_without_id_gets_synthetic_id(self):
        report = _report([{"cer": 0.0, "wer": 0.0}])
        assert report["samples"][0]["id"] == "sample_0"


class TestBuildErrorReportValidation:
    def test_mapping_input_rejected(self):
        with pytest.raises(TypeError):
            build_error_report(
                {"id": "a"}, engine="e", dataset_version="v", timings={}
            )

    def test_non_mapping_sample_rejected(self):
        with pytest.raises(ValueError, match="must be a mapping"):
            _report(["not-a-mapping"])

    def test_timings_must_be_mapping(self):
        with pytest.raises(TypeError, match="timings"):
            build_error_report(
                [], engine="e", dataset_version="v", timings=[1, 2]  # type: ignore[arg-type]
            )

    def test_hardware_must_be_mapping_when_given(self):
        with pytest.raises(TypeError, match="hardware"):
            build_error_report(
                [], engine="e", dataset_version="v", hardware="x", timings={}  # type: ignore[arg-type]
            )


# ---------------------------------------------------------------------------
# render_markdown
# ---------------------------------------------------------------------------


class TestRenderMarkdown:
    def test_contains_taxonomy_table(self):
        report = _report(
            [
                {"id": "a", "cer": 0.3, "wer": 0.4},
                {"id": "b", "cer": None, "error": "boom"},
            ]
        )
        md = render_markdown(report)
        assert "# Error report" in md
        assert "## Failure taxonomy (Master Plan §15.5)" in md
        for bucket in FAILURE_TAXONOMY:
            assert f"| {bucket} |" in md
        assert "| wrong_char_diacritic | 1 |" in md
        assert "| page_failure | 1 |" in md

    def test_contains_metadata_and_samples(self):
        report = _report(
            [{"id": "doc-001", "cer": 0.001, "wer": 0.0}],
            engine="native-pdf 2.2",
            timings={"total_ms": 42.0, "peak_rss_mb": 22.3},
        )
        md = render_markdown(report)
        assert "native-pdf 2.2" in md
        assert "v1.0" in md
        assert "total_ms: 42" in md
        assert "peak_rss_mb: 22.3" in md
        assert "| doc-001 | ok |" in md
        assert "## Per-sample results" in md

    def test_missing_metrics_render_as_na(self):
        report = _report([{"id": "a", "cer": None, "wer": None, "error": "x"}])
        md = render_markdown(report)
        assert "| a | page_failure | n/a | n/a | page_failure |" in md

    def test_vietnamese_diacritics_preserved(self):
        report = _report(
            [{"id": "hóa-đơn-001", "cer": 0.0, "wer": 0.0}],
            engine="easyocr-latin-vi",
            dataset_version="Bộ dữ liệu tiếng Việt 1.0",
        )
        md = render_markdown(report)
        assert "hóa-đơn-001" in md
        assert "tiếng Việt 1.0" in md
        assert "Bộ dữ liệu" in md

    def test_render_is_pure(self):
        report = _report([{"id": "a", "cer": 0.0, "wer": 0.0}])
        snapshot = repr(report)
        first = render_markdown(report)
        second = render_markdown(report)
        assert first == second
        assert repr(report) == snapshot

    def test_empty_hardware_and_timings(self):
        report = build_error_report(
            [], engine="e", dataset_version="v", timings={}
        )
        md = render_markdown(report)
        assert "- n/a" in md