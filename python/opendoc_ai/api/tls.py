"""TLS helpers for the FastAPI control plane.

``build_ssl_kwargs(settings)`` returns the kwargs to pass to ``uvicorn.run``
(or ``uvicorn.Config``) so the server speaks HTTPS when a cert/key pair is
configured, and plain HTTP otherwise.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from opendoc_ai.config import Settings


def build_ssl_kwargs(settings: Settings) -> dict[str, str]:
    """Return ``{"ssl_certfile": ..., "ssl_keyfile": ...}`` or ``{}``.

    Both ``tls_certfile`` and ``tls_keyfile`` must be set (and non-empty) for
    TLS to be enabled. If either is missing, empty, or unset, no TLS is
    configured and the caller should serve plain HTTP.
    """
    cert = getattr(settings, "tls_certfile", None)
    key = getattr(settings, "tls_keyfile", None)
    if not cert or not key:
        return {}
    return {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
