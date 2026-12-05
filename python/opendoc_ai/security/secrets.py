"""Secret loading and redaction for OpenDoc AI (Master Plan §18).

Provides:
- ``load_secret``: load a secret from environment variable or file path
  (Docker secrets pattern). Returns None if unset.
- ``require_secret``: like ``load_secret`` but raises ``SecretMissing`` if
  the secret is not configured.
- ``redact``: mask sensitive values in text (keys matching secret|token|
  password|apikey patterns).

Secret resolution order:
1. Environment variable ``<env_prefix><NAME>`` (e.g., ``OPENDOC_SECRET_DB_PASSWORD``)
2. File path in ``<NAME>_FILE`` environment variable (Docker secrets pattern)
3. Returns ``None`` if neither is set

Usage::

    from opendoc_ai.security.secrets import load_secret, require_secret, redact

    db_password = load_secret("db_password")
    api_key = require_secret("api_key")  # raises SecretMissing if unset
    safe_log = redact("user token=abc123 logged in")
"""

from __future__ import annotations

import os
import re

from opendoc_ai.observability.logging import REDACTED, _is_sensitive_key

__all__ = [
    "SecretMissing",
    "load_secret",
    "redact",
    "require_secret",
]


class SecretMissing(Exception):
    """Raised when a required secret is not configured."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"Required secret '{name}' is not configured")


# Regex pattern to match key=value pairs; sensitive keys are checked via
# ``_is_sensitive_key`` from observability.logging (single source of truth).
_KEY_VALUE_RE = re.compile(
    r"\b([\w-]+)\s*[=:]\s*([^\s,;\"']+)",
    re.IGNORECASE,
)


def load_secret(
    name: str,
    *,
    env_prefix: str = "OPENDOC_SECRET_",
) -> str | None:
    """Load a secret from environment or file.

    Resolution order:
    1. Environment variable ``<env_prefix><NAME>`` (uppercased)
    2. File path in ``<NAME>_FILE`` environment variable
    3. Returns ``None`` if neither is set

    Parameters
    ----------
    name:
        Secret name (e.g., "db_password", "api_key")
    env_prefix:
        Prefix for environment variable lookup (default: "OPENDOC_SECRET_")

    Returns
    -------
    The secret value as a string, or ``None`` if not configured.

    Examples
    --------
    >>> load_secret("db_password")  # reads OPENDOC_SECRET_DB_PASSWORD
    >>> load_secret("api_key")  # reads OPENDOC_SECRET_API_KEY
    """
    # Normalize name to uppercase for env var lookup
    env_name = name.upper().replace("-", "_")

    # 1. Try direct environment variable
    env_var = f"{env_prefix}{env_name}"
    value = os.environ.get(env_var)
    if value is not None:
        return value

    # 2. Try file path (Docker secrets pattern)
    file_env_var = f"{env_name}_FILE"
    file_path = os.environ.get(file_env_var)
    if file_path is not None:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except (OSError, IOError):
            # If file cannot be read, return None
            return None

    # 3. Not configured
    return None


def require_secret(
    name: str,
    *,
    env_prefix: str = "OPENDOC_SECRET_",
) -> str:
    """Load a required secret, raising ``SecretMissing`` if not configured.

    Same resolution order as ``load_secret``, but raises an exception
    instead of returning ``None`` when the secret is missing.

    Parameters
    ----------
    name:
        Secret name (e.g., "db_password", "api_key")
    env_prefix:
        Prefix for environment variable lookup (default: "OPENDOC_SECRET_")

    Returns
    -------
    The secret value as a string.

    Raises
    ------
    SecretMissing
        If the secret is not configured in environment or file.
    """
    value = load_secret(name, env_prefix=env_prefix)
    if value is None:
        raise SecretMissing(name)
    return value


def redact(text: str) -> str:
    """Redact sensitive values from text.

    Masks values of keys matching sensitive patterns (secret, token, password,
    apikey, accesskey, authorization, credential). Values are replaced with
    ``***REDACTED***``.

    Parameters
    ----------
    text:
        Text to redact

    Returns
    -------
    Text with sensitive values masked.

    Examples
    --------
    >>> redact("user token=abc123 logged in")
    'user token=***REDACTED*** logged in'
    >>> redact("api_key: secret123, password=mysecret")
    'api_key: ***REDACTED***, password=***REDACTED***'
    """
    if not isinstance(text, str):
        return text

    def _replace_match(match: re.Match) -> str:
        key = match.group(1)
        value = match.group(2)
        if not _is_sensitive_key(key):
            return match.group(0)
        return match.group(0).replace(value, REDACTED, 1)

    return _KEY_VALUE_RE.sub(_replace_match, text)
