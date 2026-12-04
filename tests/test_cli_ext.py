"""Tests for the extended CLI (batch / validate / info), keeping 'parse' intact."""

from __future__ import annotations

import json
from pathlib import Path

from opendoc_ai.cli import main

FIXTURES = Path(__file__).parent / "fixtures"


def test_validate_valid_fixture_returns_zero(capsys):
    code = main(["validate", str(FIXTURES / "simple.pdf")])
    assert code == 0
    out = capsys.readouterr().out
    assert "valid" in out
    assert "page_count: 1" in out
    assert "sha256:" in out


def test_validate_invalid_file_returns_two(tmp_path, capsys):
    bad = tmp_path / "not_a_pdf.pdf"
    bad.write_text("this is definitely not a pdf", encoding="utf-8")

    code = main(["validate", str(bad)])
    assert code == 2
    err = capsys.readouterr().err
    assert "UNSUPPORTED_FORMAT" in err


def test_validate_missing_file_returns_two(tmp_path, capsys):
    code = main(["validate", str(tmp_path / "missing.pdf")])
    assert code == 2
    assert "file not found" in capsys.readouterr().err


def test_batch_writes_json_and_markdown_for_each_pdf(tmp_path):
    code = main(["batch", str(FIXTURES), "--out", str(tmp_path)])
    assert code == 0

    expected = {p.stem for p in FIXTURES.glob("*.pdf")}
    produced_json = {p.stem for p in tmp_path.glob("*.json")}
    produced_md = {p.stem for p in tmp_path.glob("*.md")}
    assert produced_json == expected
    assert produced_md == expected

    payload = json.loads((tmp_path / "simple.json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["document"]["page_count"] == 1
    assert "Hello OpenDoc" in (tmp_path / "simple.md").read_text(encoding="utf-8")


def test_batch_accepts_single_file_target(tmp_path):
    code = main(["batch", str(FIXTURES / "simple.pdf"), "--out", str(tmp_path)])
    assert code == 0
    assert (tmp_path / "simple.json").is_file()
    assert not (tmp_path / "blank.json").exists()


def test_batch_empty_directory_returns_two(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    code = main(["batch", str(empty), "--out", str(tmp_path / "out")])
    assert code == 2
    assert "no PDF files found" in capsys.readouterr().err


def test_info_prints_page_count_size_and_sha(capsys):
    code = main(["info", str(FIXTURES / "rotated90.pdf")])
    assert code == 0
    out = capsys.readouterr().out
    assert "page_count: 1" in out
    assert "size_bytes:" in out
    assert "sha256:" in out
    # sha256 is a 64-char hex digest
    sha_line = [line for line in out.splitlines() if line.startswith("sha256:")][0]
    assert len(sha_line.split(":", 1)[1].strip()) == 64


def test_parse_still_works_and_writes_files(tmp_path):
    json_out = tmp_path / "doc.json"
    md_out = tmp_path / "doc.md"
    code = main(["parse", str(FIXTURES / "simple.pdf"), "--json", str(json_out), "--md", str(md_out)])
    assert code == 0
    assert json_out.is_file()
    assert md_out.is_file()
    assert "Hello OpenDoc" in md_out.read_text(encoding="utf-8")
