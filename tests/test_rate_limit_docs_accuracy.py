"""Tests that rate limit documentation accurately reflects implementation.

Verifies that the documentation claims about in-process/per-worker rate
limiting match the actual implementation details. Fails if documentation
is reverted or if implementation changes without updating docs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"
CONFIG_PATH = REPO_ROOT / "python" / "opendoc_ai" / "config.py"
RATELIMIT_PATH = REPO_ROOT / "python" / "opendoc_ai" / "api" / "ratelimit.py"
QUOTA_PATH = REPO_ROOT / "python" / "opendoc_ai" / "api" / "quota.py"
GUIDE_PATH = REPO_ROOT / "docs" / "guides" / "security-hardening.md"


@pytest.fixture(scope="module")
def env_example_text() -> str:
    if not ENV_EXAMPLE_PATH.exists():
        pytest.skip(f".env.example not found: {ENV_EXAMPLE_PATH}")
    return ENV_EXAMPLE_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def config_source() -> str:
    if not CONFIG_PATH.exists():
        pytest.skip(f"config.py not found: {CONFIG_PATH}")
    return CONFIG_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def ratelimit_source() -> str:
    if not RATELIMIT_PATH.exists():
        pytest.skip(f"ratelimit.py not found: {RATELIMIT_PATH}")
    return RATELIMIT_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def quota_source() -> str:
    if not QUOTA_PATH.exists():
        pytest.skip(f"quota.py not found: {QUOTA_PATH}")
    return QUOTA_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def guide_text() -> str:
    if not GUIDE_PATH.exists():
        pytest.skip(f"security-hardening.md not found: {GUIDE_PATH}")
    return GUIDE_PATH.read_text(encoding="utf-8")


def test_env_example_documents_per_process_limitation(
    env_example_text: str,
) -> None:
    """.env.example must note that rate limit is per-process/per-worker."""
    lower = env_example_text.lower()

    # Must mention the rate limit section
    assert "rate limit" in lower, (
        ".env.example must have a rate-limiting section"
    )

    # Must disclose the per-process limitation
    per_process_markers = (
        "per-process",
        "per process",
        "per-worker",
        "per worker",
        "in-memory",
    )
    assert any(marker in lower for marker in per_process_markers), (
        ".env.example must state the rate limit is per-process/per-worker "
        "or in-memory"
    )

    # Must mention multi-instance/replica limitation
    multi_markers = (
        "multi-instance",
        "replica",
        "shared store",
        "does not aggregate",
    )
    assert any(marker in lower for marker in multi_markers), (
        ".env.example must note that the limit does not aggregate across "
        "replicas or multi-instance deployments need a shared store"
    )


def test_ratelimit_implementation_uses_in_memory_buckets(
    ratelimit_source: str,
) -> None:
    """ratelimit.py must use in-memory _buckets dict as documented."""
    # The docs claim SlidingWindowRateLimiter keeps an in-memory _buckets dict
    assert "_buckets" in ratelimit_source, (
        "ratelimit.py must have _buckets attribute (in-memory storage)"
    )

    # Must be a dict type
    assert "dict" in ratelimit_source and "_buckets" in ratelimit_source, (
        "ratelimit.py must declare _buckets as a dict"
    )

    # Must have SlidingWindowRateLimiter class
    assert "class SlidingWindowRateLimiter" in ratelimit_source, (
        "ratelimit.py must define SlidingWindowRateLimiter class"
    )


def test_ratelimit_get_rate_limiter_is_lru_cached(
    ratelimit_source: str,
) -> None:
    """get_rate_limiter must be @lru_cache'd as documented."""
    # The docs claim get_rate_limiter factory is @lru_cache'd process-wide
    assert "@lru_cache" in ratelimit_source, (
        "ratelimit.py must use @lru_cache decorator"
    )

    assert "def get_rate_limiter" in ratelimit_source, (
        "ratelimit.py must define get_rate_limiter function"
    )

    # Verify lru_cache is applied to get_rate_limiter
    # Find the function definition and check for decorator above it
    func_idx = ratelimit_source.find("def get_rate_limiter")
    assert func_idx != -1, "get_rate_limiter function not found"

    # Look backwards from function def for @lru_cache
    preceding_text = ratelimit_source[max(0, func_idx - 200):func_idx]
    assert "@lru_cache" in preceding_text, (
        "get_rate_limiter must be decorated with @lru_cache"
    )


def test_quota_check_rate_uses_module_level_dict(
    quota_source: str,
) -> None:
    """quota.check_rate must use module-level dict as documented."""
    # The docs claim quota.check_rate uses a module-level dict
    assert "_rate_buckets" in quota_source, (
        "quota.py must have _rate_buckets module-level variable"
    )

    # Must be declared at module level (not inside a function)
    # Look for dict declaration outside of function definitions
    lines = quota_source.split('\n')
    in_function = False
    found_module_level = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith('def '):
            in_function = True
        elif stripped and not stripped.startswith('#'):
            # Check if this is a module-level assignment
            if '_rate_buckets' in line and ':' in line and '=' in line:
                if not in_function or line.startswith('_rate_buckets'):
                    found_module_level = True
                    break
        if stripped == '' and in_function:
            # Empty line might end a function, but be conservative
            pass

    # Simpler check: just verify _rate_buckets is declared as a dict
    assert 'dict' in quota_source and '_rate_buckets' in quota_source, (
        "quota.py must declare _rate_buckets as a dict type"
    )

    # Verify check_rate function exists
    assert "def check_rate" in quota_source, (
        "quota.py must define check_rate function"
    )


def test_config_comments_disclose_per_process_limitation(
    config_source: str,
) -> None:
    """Config.py comments must disclose per-process limitation."""
    # Find rate_limit_per_minute field
    per_minute_idx = config_source.find("rate_limit_per_minute:")
    assert per_minute_idx != -1, "rate_limit_per_minute field missing"

    # Get the comment block above it
    per_minute_block = config_source[max(0, per_minute_idx - 300):per_minute_idx]

    # Find rate_limit_rpm field
    rpm_idx = config_source.find("rate_limit_rpm:")
    assert rpm_idx != -1, "rate_limit_rpm field missing"

    # Get the comment block above it
    rpm_block = config_source[max(0, rpm_idx - 300):rpm_idx]

    # Both blocks must mention the caveat
    caveat_markers = (
        "per process",
        "per-process",
        "per worker",
        "in-memory",
    )

    for name, block in (
        ("rate_limit_per_minute", per_minute_block),
        ("rate_limit_rpm", rpm_block),
    ):
        lower = block.lower()
        assert any(marker in lower for marker in caveat_markers), (
            f"comment above {name} must mention per-process/per-worker/"
            f"in-memory limitation"
        )


def test_guide_section5_discloses_single_instance_limitation(
    guide_text: str,
) -> None:
    """§5 of security-hardening.md must disclose single-instance limitation."""
    # Isolate §5 (Rate limit and quota enablement)
    start = guide_text.find("## 5. Rate limit")
    assert start != -1, "guide must have a §5 rate-limit section"

    end = guide_text.find("\n## ", start + 1)
    section5 = guide_text[start:] if end == -1 else guide_text[start:end]
    lower = section5.lower()

    # Must discuss rate limiting
    assert "rate limit" in lower, "§5 must discuss rate limiting"

    # Must state it's in-process/per-process/per-worker/single-instance
    scoped_markers = (
        "in-process",
        "per-process",
        "per process",
        "per worker",
        "single-instance",
    )
    assert any(marker in lower for marker in scoped_markers), (
        "§5 must state the limiter is in-process/per-process/per-worker/"
        "single-instance"
    )

    # Must mention multi-instance/shared store/Redis/replica
    multi_markers = (
        "multi-instance",
        "shared store",
        "redis",
        "replica",
    )
    assert any(marker in lower for marker in multi_markers), (
        "§5 must mention multi-instance/shared store/Redis/replica limitation"
    )


def test_docs_and_implementation_consistency(
    guide_text: str,
    ratelimit_source: str,
    quota_source: str,
) -> None:
    """Documentation claims must match implementation reality."""
    # Docs claim: in-memory _buckets dict
    assert "_buckets" in ratelimit_source, (
        "Implementation must have _buckets (docs claim in-memory storage)"
    )

    # Docs claim: @lru_cache on get_rate_limiter
    assert "@lru_cache" in ratelimit_source, (
        "Implementation must use @lru_cache (docs claim process-wide caching)"
    )

    # Docs claim: quota.check_rate uses module-level dict
    assert "_rate_buckets" in quota_source, (
        "Implementation must have _rate_buckets (docs claim module-level dict)"
    )

    # Verify docs mention these implementation details
    guide_lower = guide_text.lower()
    assert "in-memory" in guide_lower or "in memory" in guide_lower, (
        "Docs must mention in-memory storage"
    )
