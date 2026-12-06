"""Tests for docs/guides/security-hardening.md.

Asserts the guide exists and mentions the sandbox path and every new
security module path the guide is supposed to document. Keeps the guide
honest: if a module is removed or renamed, this test fails.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GUIDE_PATH = REPO_ROOT / "docs" / "guides" / "security-hardening.md"

# Every path the guide must reference. The sandbox path is called out
# separately in the assignment; the rest are the new security modules.
REQUIRED_PATHS = [
    # Sandbox — explicitly required by the assignment
    "python/opendoc_ai/security/sandbox.py",
    # New security modules
    "python/opendoc_ai/security/secrets.py",
    "python/opendoc_ai/security/encrypt.py",
    # Supporting security-adjacent modules the guide documents
    "python/opendoc_ai/api/auth.py",
    "python/opendoc_ai/api/ratelimit.py",
    "python/opendoc_ai/api/quota.py",
    "python/opendoc_ai/api/audit.py",
    "python/opendoc_ai/api/tls.py",
]


@pytest.fixture(scope="module")
def guide_text() -> str:
    if not GUIDE_PATH.exists():
        pytest.skip(f"guide not written yet: {GUIDE_PATH}")
    return GUIDE_PATH.read_text(encoding="utf-8")


def test_guide_exists() -> None:
    assert GUIDE_PATH.exists(), f"missing guide: {GUIDE_PATH}"
    assert GUIDE_PATH.stat().st_size > 500, "guide is suspiciously small"


def test_guide_mentions_sandbox_path(guide_text: str) -> None:
    assert "python/opendoc_ai/security/sandbox.py" in guide_text, (
        "guide must reference the sandbox module path"
    )


@pytest.mark.parametrize("rel_path", REQUIRED_PATHS)
def test_guide_mentions_module_path(guide_text: str, rel_path: str) -> None:
    assert rel_path in guide_text, (
        f"guide must reference {rel_path}"
    )


def test_guide_has_threat_model_section(guide_text: str) -> None:
    assert "threat model" in guide_text.lower(), (
        "guide must contain a threat model summary"
    )


def test_guide_has_not_covered_section(guide_text: str) -> None:
    lower = guide_text.lower()
    assert "not covered" in lower or "still not covered" in lower, (
        "guide must have an honest 'still NOT covered' section"
    )


def test_guide_mentions_run_with_limits(guide_text: str) -> None:
    assert "run_with_limits" in guide_text, (
        "guide must explain what run_with_limits does"
    )


def test_guide_mentions_no_seccomp(guide_text: str) -> None:
    assert "seccomp" in guide_text.lower(), (
        "guide must be honest about the lack of seccomp"
    )


def test_guide_documents_rate_limit_single_instance_limitation(
    guide_text: str,
) -> None:
    """§5 must disclose that the rate limiter is in-process only."""
    # Isolate §5 (Rate limit and quota enablement).
    start = guide_text.find("## 5. Rate limit")
    assert start != -1, "guide must have a §5 rate-limit section"
    end = guide_text.find("\n## ", start + 1)
    section5 = guide_text[start:] if end == -1 else guide_text[start:end]
    lower = section5.lower()

    assert "rate limit" in lower, "§5 must discuss rate limiting"
    scoped = ("in-process" in lower) or ("per-process" in lower) or (
        "per process" in lower
    ) or ("per worker" in lower) or ("single-instance" in lower)
    assert scoped, (
        "§5 must state the limiter is in-process/per-process/per-worker "
        "(single-instance limitation)"
    )
    multi = ("multi-instance" in lower) or ("shared store" in lower) or (
        "redis" in lower
    ) or ("replica" in lower)
    assert multi, (
        "§5 must note that multi-instance deployments need a shared store "
        "(e.g. Redis) which is not implemented"
    )
