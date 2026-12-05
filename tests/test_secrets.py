"""Tests for secret loading and redaction (``opendoc_ai.security.secrets``)."""

from __future__ import annotations

import os
import tempfile

import pytest

from opendoc_ai.security.secrets import (
    SecretMissing,
    load_secret,
    redact,
    require_secret,
)


@pytest.fixture
def clean_env(monkeypatch):
    """Remove any OPENDOC_SECRET_* and *_FILE vars that could leak between tests."""
    for key in list(os.environ.keys()):
        if key.startswith("OPENDOC_SECRET_") or key.endswith("_FILE"):
            monkeypatch.delenv(key, raising=False)
    yield monkeypatch


def test_load_secret_from_env_var(clean_env):
    clean_env.setenv("OPENDOC_SECRET_DB_PASSWORD", "s3cret")
    assert load_secret("db_password") == "s3cret"


def test_load_secret_from_env_var_uppercased(clean_env):
    clean_env.setenv("OPENDOC_SECRET_API_KEY", "key-123")
    assert load_secret("api_key") == "key-123"


def test_load_secret_from_file_path(clean_env, tmp_path):
    secret_file = tmp_path / "db_pass.txt"
    secret_file.write_text("file-secret-value\n", encoding="utf-8")
    clean_env.setenv("DB_PASSWORD_FILE", str(secret_file))
    assert load_secret("db_password") == "file-secret-value"


def test_load_secret_env_var_takes_precedence_over_file(clean_env, tmp_path):
    secret_file = tmp_path / "db_pass.txt"
    secret_file.write_text("from-file", encoding="utf-8")
    clean_env.setenv("OPENDOC_SECRET_DB_PASSWORD", "from-env")
    clean_env.setenv("DB_PASSWORD_FILE", str(secret_file))
    assert load_secret("db_password") == "from-env"


def test_load_secret_returns_none_when_unset(clean_env):
    assert load_secret("nonexistent_secret") is None


def test_load_secret_returns_none_when_file_missing(clean_env):
    clean_env.setenv("MISSING_FILE", "/nonexistent/path/secret.txt")
    assert load_secret("missing") is None


def test_load_secret_custom_prefix(clean_env):
    clean_env.setenv("MYAPP_DB_PASSWORD", "custom-prefix")
    assert load_secret("db_password", env_prefix="MYAPP_") == "custom-prefix"


def test_load_secret_strips_whitespace_from_file(clean_env, tmp_path):
    secret_file = tmp_path / "token.txt"
    secret_file.write_text("  token-value  \n", encoding="utf-8")
    clean_env.setenv("TOKEN_FILE", str(secret_file))
    assert load_secret("token") == "token-value"


def test_require_secret_returns_value(clean_env):
    clean_env.setenv("OPENDOC_SECRET_API_KEY", "required-key")
    assert require_secret("api_key") == "required-key"


def test_require_secret_raises_when_missing(clean_env):
    with pytest.raises(SecretMissing) as exc_info:
        require_secret("missing_secret")
    assert "missing_secret" in str(exc_info.value)


def test_require_secret_raises_with_correct_name(clean_env):
    with pytest.raises(SecretMissing) as exc_info:
        require_secret("database_password")
    assert exc_info.value.name == "database_password"


def test_redact_masks_token(clean_env):
    text = "user token=abc123 logged in"
    result = redact(text)
    assert "abc123" not in result
    assert "***REDACTED***" in result


def test_redact_masks_password(clean_env):
    text = "password=mysecret123"
    result = redact(text)
    assert "mysecret123" not in result
    assert "***REDACTED***" in result


def test_redact_masks_apikey(clean_env):
    text = "apikey: secret-key-value"
    result = redact(text)
    assert "secret-key-value" not in result
    assert "***REDACTED***" in result


def test_redact_masks_multiple_secrets(clean_env):
    text = "api_key=key1, password=pass2, token=tok3"
    result = redact(text)
    assert "key1" not in result
    assert "pass2" not in result
    assert "tok3" not in result
    assert result.count("***REDACTED***") == 3


def test_redact_preserves_non_sensitive_text(clean_env):
    text = "user john logged in at 2024-01-01"
    result = redact(text)
    assert result == text


def test_redact_handles_empty_string(clean_env):
    assert redact("") == ""


def test_redact_handles_non_string(clean_env):
    assert redact(None) is None
    assert redact(123) == 123
