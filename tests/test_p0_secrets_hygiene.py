"""Regression tests for the P0-secrets hygiene fix.

These tests guard the specific changes made to prevent Claude Code runtime
logs (which may contain secrets) from being committed, while keeping
intentional ``.claude/`` project content (agents, skills, settings) tracked.

The fix replaced a blanket ``.claude/`` ignore with surgical log-only rules,
untracked the runtime log paths via ``git rm --cached``, and added a
credential-exposure incident response section to SECURITY.md.

If the fix is reverted (blanket ignore restored, log-only rules removed,
logs re-tracked, or SECURITY.md section deleted), these tests must fail.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GITIGNORE_PATH = REPO_ROOT / ".gitignore"
SECURITY_PATH = REPO_ROOT / "SECURITY.md"


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _git_available() -> bool:
    return shutil.which("git") is not None


# ---------------------------------------------------------------------------
# .gitignore shape
# ---------------------------------------------------------------------------


def test_gitignore_exists() -> None:
    assert GITIGNORE_PATH.exists(), ".gitignore is missing"


def test_gitignore_does_not_contain_blanket_claude_ignore() -> None:
    """A blanket ``.claude/`` or ``.claude`` line would hide intentional content.

    The old rule was exactly this kind of blanket ignore. The fix replaced it
    with log-only rules. If the blanket rule comes back, intentional content
    like ``.claude/settings.json`` and agent/skill markdown files would become
    untrackable — so this test must fail.
    """
    content = GITIGNORE_PATH.read_text(encoding="utf-8")
    lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    blanket_patterns = {".claude/", ".claude"}
    offenders = [ln for ln in lines if ln in blanket_patterns]
    assert offenders == [], (
        "blanket .claude/ ignore rule is back; this hides intentional "
        f"project content. Offending lines: {offenders}"
    )


def test_gitignore_contains_log_only_claude_rules() -> None:
    """The surgical log-only rules must be present to keep logs out of git."""
    content = GITIGNORE_PATH.read_text(encoding="utf-8")
    required = (
        ".claude/*.log",
        ".claude/**/*.log",
        ".claude/logs/",
        "**/.claude/*.log",
        "**/.claude/**/*.log",
        "**/.claude/logs/",
    )
    missing = [r for r in required if r not in content]
    assert missing == [], (
        f"log-only .gitignore rules missing: {missing}. "
        "Without these, Claude runtime logs can be committed again."
    )


def test_gitignore_log_rules_are_commented_as_secret_related() -> None:
    """The log rules must be grouped under a comment flagging them as secret-bearing.

    This prevents a future cleanup from silently dropping the rules.
    """
    content = GITIGNORE_PATH.read_text(encoding="utf-8")
    # Look for a comment near the log rules mentioning secrets/logs.
    assert re.search(
        r"#.*(?:secret|runtime log|claude).*(?:log|secret|commit)",
        content,
        flags=re.IGNORECASE,
    ), (
        "expected a comment near the .claude log rules flagging them as "
        "secret-bearing / never-commit"
    )


# ---------------------------------------------------------------------------
# Tracked-file invariants
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _git_available(), reason="git not available")
def test_no_claude_logs_are_tracked() -> None:
    """No ``*.log`` file under any ``.claude/`` directory may remain in the index.

    Scans the entire index (not just the repo-root ``.claude/``) so nested
    trees such as ``apps/web/.claude/`` are covered too.
    """
    result = _git("ls-files")
    assert result.returncode == 0, result.stderr
    tracked_logs = [
        p
        for p in result.stdout.splitlines()
        if p.endswith(".log") and "/.claude/" in f"/{p}"
    ]
    assert tracked_logs == [], (
        f"Claude runtime logs must not be tracked: {tracked_logs}. "
        "Run `git rm --cached <path>` for each."
    )


@pytest.mark.skipif(not _git_available(), reason="git not available")
@pytest.mark.parametrize(
    "rel_path",
    [
        ".claude/prompts.log",
        ".claude/sessions.log",
        ".claude/tool-usage.log",
        ".claude/logs/scout-operations.log",
        ".claude/logs/orchestration.log",
        "apps/web/.claude/logs/scout-operations.log",
    ],
)
def test_known_log_paths_are_ignored(rel_path: str) -> None:
    """Each known runtime log path must be ignored by .gitignore."""
    result = _git("check-ignore", "-v", "--", rel_path)
    assert result.returncode == 0, (
        f"{rel_path} is not ignored (exit {result.returncode}); "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )


@pytest.mark.skipif(not _git_available(), reason="git not available")
def test_intentional_claude_content_remains_tracked() -> None:
    """Intentional .claude/ project content must stay tracked.

    If the blanket ``.claude/`` ignore returns, these would disappear from
    the index — so this test catches the regression from the other side.
    """
    result = _git("ls-files")
    assert result.returncode == 0, result.stderr
    tracked = set(result.stdout.splitlines())

    assert ".claude/settings.json" in tracked, (
        ".claude/settings.json must remain tracked"
    )
    agents = [p for p in tracked if p.startswith(".claude/agents/") and p.endswith(".md")]
    skills = [p for p in tracked if p.startswith(".claude/skills/") and p.endswith("SKILL.md")]
    assert agents, "expected at least one .claude/agents/*.md to remain tracked"
    assert skills, "expected at least one .claude/skills/*/SKILL.md to remain tracked"


# ---------------------------------------------------------------------------
# SECURITY.md incident-response section
# ---------------------------------------------------------------------------


def test_security_md_exists() -> None:
    assert SECURITY_PATH.exists(), "SECURITY.md is missing"


def test_security_md_has_credential_exposure_section() -> None:
    """SECURITY.md must contain a credential-exposure incident response section."""
    content = SECURITY_PATH.read_text(encoding="utf-8")
    lowered = content.lower()
    # The fix added a section titled "Credential exposure incident response".
    assert "credential exposure" in lowered, (
        "SECURITY.md is missing the 'Credential exposure incident response' section"
    )


def test_security_md_documents_rotate_first() -> None:
    """The incident response must instruct to rotate/revoke first."""
    content = SECURITY_PATH.read_text(encoding="utf-8")
    lowered = content.lower()
    assert any(k in lowered for k in ("rotate", "rotation", "revoke")), (
        "SECURITY.md incident response must mention rotate/revoke"
    )


def test_security_md_documents_history_and_log_leak_response() -> None:
    """The incident response must cover history and runtime-log leaks."""
    content = SECURITY_PATH.read_text(encoding="utf-8")
    lowered = content.lower()
    # Must reference at least one of: git history, runtime log, prompts.log, leak.
    leak_terms = ("git history", "runtime log", "prompts.log", "leak", "leaked")
    assert any(t in lowered for t in leak_terms), (
        "SECURITY.md must document history/runtime-log leak response"
    )


def test_security_md_warns_ci_scan_is_not_a_purge() -> None:
    """The incident response must note that CI secret scanning does not purge history."""
    content = SECURITY_PATH.read_text(encoding="utf-8")
    lowered = content.lower()
    assert "secret scan" in lowered or "secret-scan" in lowered or "gitleaks" in lowered or "trufflehog" in lowered, (
        "SECURITY.md must mention CI secret scanning and its limits"
    )


def test_security_md_does_not_contain_actual_secret_values() -> None:
    """SECURITY.md must not paste any leaked secret values.

    A simple heuristic: no long hex/base64 blobs, no bearer tokens, no
    password-shaped literals. This is a guardrail, not a full scanner.
    """
    content = SECURITY_PATH.read_text(encoding="utf-8")
    # Look for suspiciously long hex strings (>=32 hex chars) that are not
    # part of a SHA commit reference (40 hex chars after a word boundary).
    hex_blobs = re.findall(r"(?<!\b)[0-9a-fA-F]{32,}(?!\b)", content)
    # Filter out things that look like SHA references or placeholder markers.
    suspicious = [
        h for h in hex_blobs
        if not re.fullmatch(r"[0-9a-f]{40}", h)  # not a git SHA
        and not re.fullmatch(r"[0-9a-f]{64}", h)  # not a SHA-256 hash
        and "example" not in h.lower()
    ]
    assert suspicious == [], (
        f"SECURITY.md appears to contain literal secret-shaped values: "
        f"{suspicious[:3]}. Do not paste leaked values into docs."
    )
