"""Tests for the ``opendoc eval`` CLI subcommand.

Covers happy paths (manifest load, engine run, report write), error paths
(missing manifest, empty manifest, bad engine, unreadable samples), and
ensures the subcommand is registered without breaking the original four
commands. All tests run offline — no network, no OCR, no LLM.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opendoc_ai.cli import main


def _write_manifest(tmp_path: Path, samples: list[dict], name: str = "manifest.json") -> Path:
    manifest = tmp_path / name
    manifest.write_text(json.dumps(samples, ensure_ascii=False), encoding="utf-8")
    return manifest


def _write_sample(tmp_path: Path, sample_id: str, content: str) -> Path:
    path = tmp_path / f"{sample_id}.txt"
    path.write_text(content, encoding="utf-8")
    return path


class TestCliEvalHappyPath:
    """Successful benchmark runs."""

    def test_eval_perfect_match_scores_zero(self, tmp_path, capsys):
        doc = _write_sample(tmp_path, "s1", "hello world")
        manifest = _write_manifest(
            tmp_path,
            [{"id": "s1", "path": doc.name, "ground_truth_text": "hello world"}],
        )
        code = main(["eval", "--manifest", str(manifest)])
        out = capsys.readouterr().out
        assert code == 0
        assert "mean_cer: 0.0000" in out
        assert "mean_wer: 0.0000" in out
        assert "scored:   1" in out

    def test_eval_partial_match_scores_between_zero_and_one(self, tmp_path, capsys):
        doc = _write_sample(tmp_path, "s1", "hello wrld")
        manifest = _write_manifest(
            tmp_path,
            [{"id": "s1", "path": doc.name, "ground_truth_text": "hello world"}],
        )
        code = main(["eval", "--manifest", str(manifest)])
        out = capsys.readouterr().out
        assert code == 0
        # One substitution over 11 characters.
        assert "mean_cer: 0.0909" in out

    def test_eval_writes_json_report(self, tmp_path, capsys):
        doc = _write_sample(tmp_path, "s1", "abc")
        manifest = _write_manifest(
            tmp_path,
            [{"id": "s1", "path": doc.name, "ground_truth_text": "abc"}],
        )
        out_path = tmp_path / "reports" / "eval.json"
        code = main(["eval", "--manifest", str(manifest), "--out", str(out_path)])
        assert code == 0
        assert out_path.is_file()
        report = json.loads(out_path.read_text(encoding="utf-8"))
        assert report["aggregate"]["count"] == 1
        assert report["aggregate"]["mean_cer"] == pytest.approx(0.0)
        assert report["samples"][0]["id"] == "s1"

    def test_eval_multiple_samples_aggregates(self, tmp_path, capsys):
        good = _write_sample(tmp_path, "good", "exact match")
        bad = _write_sample(tmp_path, "bad", "wrong text entirely")
        manifest = _write_manifest(
            tmp_path,
            [
                {"id": "good", "path": good.name, "ground_truth_text": "exact match"},
                {"id": "bad", "path": bad.name, "ground_truth_text": "exact match"},
            ],
        )
        code = main(["eval", "--manifest", str(manifest)])
        out = capsys.readouterr().out
        assert code == 0
        assert "samples:  2" in out
        assert "scored:   2" in out
        # Mean CER strictly between 0 and 1.
        assert "mean_cer: 0." in out

    def test_eval_jsonl_manifest(self, tmp_path, capsys):
        doc = _write_sample(tmp_path, "s1", "line one")
        manifest = tmp_path / "manifest.jsonl"
        manifest.write_text(
            json.dumps({"id": "s1", "path": doc.name, "ground_truth_text": "line one"}) + "\n",
            encoding="utf-8",
        )
        code = main(["eval", "--manifest", str(manifest)])
        out = capsys.readouterr().out
        assert code == 0
        assert "mean_cer: 0.0000" in out

    def test_eval_base_dir_resolves_relative_paths(self, tmp_path, capsys):
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "s1.txt").write_text("relative path sample", encoding="utf-8")
        manifests = tmp_path / "manifests"
        manifests.mkdir()
        manifest = _write_manifest(
            manifests,
            [{"id": "s1", "path": "s1.txt", "ground_truth_text": "relative path sample"}],
        )
        code = main(
            ["eval", "--manifest", str(manifest), "--base-dir", str(docs)]
        )
        out = capsys.readouterr().out
        assert code == 0
        assert "mean_cer: 0.0000" in out

    def test_eval_vietnamese_text(self, tmp_path, capsys):
        text = "Tổng cộng: 1.100.000 VNĐ"
        doc = _write_sample(tmp_path, "vi", text)
        manifest = _write_manifest(
            tmp_path,
            [{"id": "vi", "path": doc.name, "ground_truth_text": text}],
        )
        code = main(["eval", "--manifest", str(manifest)])
        out = capsys.readouterr().out
        assert code == 0
        assert "mean_cer: 0.0000" in out


class TestCliEvalErrors:
    """Error paths return exit code 2 with a message on stderr."""

    def test_missing_manifest_returns_two(self, tmp_path, capsys):
        code = main(["eval", "--manifest", str(tmp_path / "nope.json")])
        err = capsys.readouterr().err
        assert code == 2
        assert "manifest not found" in err

    def test_empty_manifest_returns_two(self, tmp_path, capsys):
        manifest = tmp_path / "empty.json"
        manifest.write_text("[]", encoding="utf-8")
        code = main(["eval", "--manifest", str(manifest)])
        err = capsys.readouterr().err
        assert code == 2
        assert "no samples" in err

    def test_invalid_json_manifest_returns_two(self, tmp_path, capsys):
        manifest = tmp_path / "bad.json"
        manifest.write_text("{not json", encoding="utf-8")
        code = main(["eval", "--manifest", str(manifest)])
        err = capsys.readouterr().err
        assert code == 2
        assert "failed to load manifest" in err

    def test_manifest_missing_keys_returns_two(self, tmp_path, capsys):
        manifest = tmp_path / "bad2.json"
        manifest.write_text(json.dumps([{"id": "a"}]), encoding="utf-8")
        code = main(["eval", "--manifest", str(manifest)])
        err = capsys.readouterr().err
        assert code == 2
        assert "failed to load manifest" in err

    def test_all_samples_fail_returns_one(self, tmp_path, capsys):
        # Sample path does not exist -> engine error for every sample.
        manifest = _write_manifest(
            tmp_path,
            [{"id": "ghost", "path": "does-not-exist.txt", "ground_truth_text": "x"}],
        )
        code = main(["eval", "--manifest", str(manifest)])
        out = capsys.readouterr()
        assert code == 1
        assert "failed:   1" in out.out
        assert "scored:   0" in out.out

    def test_unknown_engine_returns_two(self, tmp_path, capsys):
        # argparse choices rejects unknown engines before dispatch; simulate
        # by calling the resolver path with a valid argparse value that the
        # handler still rejects (defensive). Here we assert argparse rejects.
        with pytest.raises(SystemExit) as excinfo:
            main(
                [
                    "eval",
                    "--manifest",
                    str(tmp_path / "m.json"),
                    "--engine",
                    "bogus",
                ]
            )
        assert excinfo.value.code == 2


class TestCliEvalRegistration:
    """The eval subcommand is registered without breaking existing commands."""

    def test_eval_subcommand_registered(self):
        from opendoc_ai.cli import build_parser

        parser = build_parser()
        # --help exits 0 and prints usage containing eval.
        with pytest.raises(SystemExit) as excinfo:
            parser.parse_args(["eval", "--help"])
        assert excinfo.value.code == 0

    def test_original_commands_still_registered(self):
        from opendoc_ai.cli import build_parser

        parser = build_parser()
        for cmd in ("parse", "batch", "validate", "info", "eval"):
            # Each subcommand parser exists (parse would fail on missing args).
            with pytest.raises(SystemExit) as excinfo:
                parser.parse_args([cmd])
            # Missing required args -> exit 2 (argparse default).
            assert excinfo.value.code == 2

    def test_eval_requires_manifest(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as excinfo:
            main(["eval"])
        assert excinfo.value.code == 2

    def test_eval_module_docstring_documents_command(self):
        import opendoc_ai.cli as cli_mod

        assert "opendoc eval" in (cli_mod.__doc__ or "")
