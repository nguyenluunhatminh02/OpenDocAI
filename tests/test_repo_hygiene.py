"""Repository hygiene checks for Claude Code runtime logs and credential guidance.

Guards against re-committing Claude Code runtime logs (which may contain
secrets) while ensuring intentional ``.claude/`` project content stays tracked,
and that SECURITY.md documents credential rotation for log/history leaks.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Representative intentional .claude/ content that must remain tracked.
INTENTIONAL_CLAUDE_PATHS = [
    ".claude/settings.json",
]

# Runtime log paths that must be ignored by .gitignore (root + nested).
CLAUDE_LOG_PATHS = [
    ".claude/prompts.log",
    ".claude/sessions.log",
    ".claude/tool-usage.log",
    ".claude/logs/scout-operations.log",
    "apps/web/.claude/logs/scout-operations.log",
]

# Patterns that .gitignore must use to cover the runtime logs.
LOG_ONLY_GITIGNORE_MARKERS = (
    ".claude/*.log",
    ".claude/**/*.log",
    ".claude/logs/",
    "**/.claude/*.log",
    "**/.claude/**/*.log",
    "**/.claude/logs/",
)


def _git_available() -> bool:
    return shutil.which("git") is not None


def _run_git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(not _git_available(), reason="git not available")
def test_no_tracked_claude_logs() -> None:
    """No ``*.log`` path under any ``.claude/`` directory may remain tracked.

    Scans the entire index (not just the repo-root ``.claude/``) so nested
    trees such as ``apps/web/.claude/`` are covered too.
    """
    result = _run_git("ls-files")
    assert result.returncode == 0, result.stderr
    tracked_logs = [
        line
        for line in result.stdout.splitlines()
        if line.endswith(".log") and "/.claude/" in f"/{line}"
    ]
    assert tracked_logs == [], (
        f"Claude runtime logs must not be tracked; found: {tracked_logs}"
    )


@pytest.mark.skipif(not _git_available(), reason="git not available")
@pytest.mark.parametrize("rel_path", CLAUDE_LOG_PATHS)
def test_gitignore_covers_claude_logs(rel_path: str) -> None:
    """Each runtime log path must be ignored by a log-only .gitignore rule."""
    result = _run_git("check-ignore", "-v", "--", rel_path)
    assert result.returncode == 0, (
        f"{rel_path} is not ignored by .gitignore (exit {result.returncode}): "
        f"{result.stdout}{result.stderr}"
    )
    matched = result.stdout.strip()
    assert any(marker in matched for marker in LOG_ONLY_GITIGNORE_MARKERS), (
        f"matched pattern for {rel_path} must be a log-only rule, got: {matched}"
    )


@pytest.mark.skipif(not _git_available(), reason="git not available")
def test_claude_intentional_content_still_tracked() -> None:
    """Intentional .claude/ project content must stay tracked (no blanket ignore)."""
    result = _run_git("ls-files")
    assert result.returncode == 0, result.stderr
    tracked = set(result.stdout.splitlines())

    for path in INTENTIONAL_CLAUDE_PATHS:
        assert path in tracked, f"expected intentional path tracked: {path}"

    # At least one agent and one skill must remain tracked.
    agents = [p for p in tracked if p.startswith(".claude/agents/") and p.endswith(".md")]
    skills = [p for p in tracked if p.startswith(".claude/skills/") and "/SKILL.md" in p]
    assert agents, "expected at least one .claude/agents/*.md to remain tracked"
    assert skills, "expected at least one .claude/skills/*/SKILL.md to remain tracked"


def test_security_md_documents_credential_rotation() -> None:
    """SECURITY.md must document rotation and history/log-leak response."""
    security_path = REPO_ROOT / "SECURITY.md"
    assert security_path.exists(), "SECURITY.md is missing"
    content = security_path.read_text(encoding="utf-8")
    lowered = content.lower()

    rotation_keywords = ("rotate", "rotation", "revoke")
    assert any(k in lowered for k in rotation_keywords), (
        "SECURITY.md must document credential rotation/revocation"
    )

    leak_keywords = (
        "git history",
        "runtime log",
        "prompts.log",
        "leak",
        "leaked",
    )
    assert any(k in lowered for k in leak_keywords), (
        "SECURITY.md must document history/runtime-log leak response"
    )


@pytest.mark.skipif(not _git_available(), reason="git not available")
def test_prompts_log_not_in_index() -> None:
    """``.claude/prompts.log`` must not be present in the index/worktree tracking."""
    # Prefer the worktree index check: fails while the path is still tracked.
    result = _run_git("ls-files", "--error-unmatch", "--", ".claude/prompts.log")
    assert result.returncode != 0, (
        ".claude/prompts.log is still tracked; untrack with git rm --cached"
    )
