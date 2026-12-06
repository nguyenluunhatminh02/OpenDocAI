"""Multi-tenant authorization (Master Plan §17.4).

Resolves workspace/role from API key or session — never trusts client-supplied
workspace headers for authorization decisions.  When authentication is disabled
(``OPENDOC_API_KEY`` unset) the module falls back to the ``X-Workspace`` header
with a default ``owner`` role so local/self-host usage remains backward-compatible.

API key → (workspace, role) mapping is configured via the ``OPENDOC_API_KEYS``
environment variable:

    OPENDOC_API_KEYS="key1:ws_acme:owner,key2:ws_acme:reviewer,key3:ws_global:viewer"

Each entry is ``<api_key>:<workspace_name>:<role>``.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException, Request

ROLE_MATRIX: dict[str, set[str]] = {
    "owner": {"documents:read", "documents:write", "documents:delete", "review:write", "artifacts:read"},
    "reviewer": {"documents:read", "review:write", "artifacts:read"},
    "viewer": {"documents:read"},
}

VALID_ROLES = frozenset(ROLE_MATRIX.keys())
VALID_ACTIONS: frozenset[str] = frozenset(
    action for perms in ROLE_MATRIX.values() for action in perms
)

_API_KEY_ENV = "OPENDOC_API_KEY"
_API_KEYS_ENV = "OPENDOC_API_KEYS"
_WORKSPACE_HEADER = "X-Workspace"
_DEFAULT_WORKSPACE = "default"
_DEFAULT_ROLE = "owner"


@dataclass(frozen=True)
class Principal:
    workspace: str
    role: str
    api_key: Optional[str] = None

    @property
    def principal_id(self) -> str:
        """Stable, non-secret identifier safe for audit logs (never the raw key)."""
        if self.api_key:
            return "key_" + hashlib.sha256(self.api_key.encode()).hexdigest()[:12]
        return f"local:{self.workspace}:{self.role}"


def _auth_enabled() -> bool:
    return bool(os.environ.get(_API_KEY_ENV, "").strip())


def _parse_api_keys() -> dict[str, tuple[str, str]]:
    raw = os.environ.get(_API_KEYS_ENV, "").strip()
    if not raw:
        return {}
    mapping: dict[str, tuple[str, str]] = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) != 3:
            continue
        key, workspace, role = (p.strip() for p in parts)
        if not key or not workspace or role not in VALID_ROLES:
            continue
        mapping[key] = (workspace, role)
    return mapping


def resolve_workspace(request: Request) -> Principal:
    if not _auth_enabled():
        header_ws = (request.headers.get(_WORKSPACE_HEADER) or "").strip()
        workspace = header_ws or _DEFAULT_WORKSPACE
        return Principal(workspace=workspace, role=_DEFAULT_ROLE)

    provided_key = (request.headers.get("X-API-Key") or "").strip()
    if not provided_key:
        raise HTTPException(status_code=401, detail="missing_api_key")

    configured_key = os.environ.get(_API_KEY_ENV, "").strip()
    key_registry = _parse_api_keys()

    if provided_key == configured_key:
        if provided_key in key_registry:
            ws, role = key_registry[provided_key]
            return Principal(workspace=ws, role=role, api_key=provided_key)
        # The global key alone is no longer sufficient: it must also appear
        # in the OPENDOC_API_KEYS registry to be bound to a workspace/role.
        # Never fall back to the client-supplied X-Workspace header when
        # authentication is enabled — that would let any key holder pick an
        # arbitrary tenant.
        raise HTTPException(status_code=401, detail="invalid_api_key")

    if provided_key in key_registry:
        ws, role = key_registry[provided_key]
        return Principal(workspace=ws, role=role, api_key=provided_key)

    raise HTTPException(status_code=401, detail="invalid_api_key")


def check(role: str, action: str) -> bool:
    if role not in VALID_ROLES:
        return False
    if action not in VALID_ACTIONS:
        return False
    return action in ROLE_MATRIX[role]


def require_workspace(principal: Principal, resource_workspace: str) -> None:
    """Raise 403 when the principal's workspace does not own the resource."""
    if principal.workspace != resource_workspace:
        raise HTTPException(status_code=403, detail="cross_tenant_access_denied")


def require_authorization(request: Request, action: str) -> Principal:
    principal = resolve_workspace(request)
    if not check(principal.role, action):
        raise HTTPException(status_code=403, detail="insufficient_permissions")
    request.state.workspace = principal.workspace
    request.state.role = principal.role
    request.state.principal = principal
    return principal
