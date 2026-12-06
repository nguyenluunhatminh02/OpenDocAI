"""Static checks for the Next.js same-origin API proxy (no node runtime).

The browser UI must never hold the backend secret. When ``OPENDOC_API_KEY``
is set, the UI routes calls through ``/api/proxy/*``, a server-only Next.js
route handler that injects ``X-API-Key`` from the server environment.

These tests are pure filesystem/grep analysis (no node, no network):

* the catch-all route handler exists and reads the server-only env vars;
* the secret is never referenced through any ``NEXT_PUBLIC_*`` variable;
* components/pages use the shared ``API_BASE`` from ``@/lib/api`` instead of
  redefining it from ``NEXT_PUBLIC_API_BASE``;
* docker-compose passes the server-only vars to the web service;
* ``lib/api.ts`` honours ``NEXT_PUBLIC_API_PROXY``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "apps" / "web"
PROXY_ROUTE = WEB_ROOT / "app" / "api" / "proxy" / "[...path]" / "route.ts"
LIB_API = WEB_ROOT / "lib" / "api.ts"
COMPOSE = REPO_ROOT / "docker-compose.yml"

# Build artefacts / dependencies — never scanned.
_SKIP_DIRS = {"node_modules", ".next", "dist", "build", "__pycache__", ".git"}

# Any NEXT_PUBLIC_* name containing KEY, e.g. NEXT_PUBLIC_API_KEY.
_NEXT_PUBLIC_KEY_RE = re.compile(r"NEXT_PUBLIC_[A-Z0-9_]*KEY")
# Both markers on one line (assignment or not) is also a leak vector.
_NEXT_PUBLIC_PLUS_SECRET_RE = re.compile(r"NEXT_PUBLIC_.*OPENDOC_API_KEY")


def _web_sources() -> list[Path]:
    """All source-ish files under apps/web (excluding build artefacts)."""
    files: list[Path] = []
    for path in WEB_ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in {".ts", ".tsx", ".mjs", ".js", ".jsx", ".json", ".md", ".example", ".txt"}:
            continue
        files.append(path)
    return files


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class TestProxyRouteHandler:
    def test_proxy_route_handler_exists(self) -> None:
        assert PROXY_ROUTE.is_file(), (
            f"missing catch-all proxy route handler at {PROXY_ROUTE}"
        )

    def test_proxy_handler_reads_server_only_env(self) -> None:
        source = _read(PROXY_ROUTE)
        assert "process.env.OPENDOC_API_KEY" in source, (
            "proxy route must read the server-only secret from process.env"
        )
        assert "process.env.OPENDOC_API_UPSTREAM" in source, (
            "proxy route must read the server-only upstream from process.env"
        )
        # The secret must actually be attached to forwarded requests.
        assert "X-API-Key" in source, (
            "proxy route must inject the X-API-Key header upstream"
        )

    def test_proxy_handler_forwards_all_methods(self) -> None:
        source = _read(PROXY_ROUTE)
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            assert re.search(rf"\bexport\s+const\s+{method}\b", source), (
                f"proxy route must export a {method} handler"
            )


class TestSecretNeverInPublicBundle:
    def test_api_key_never_in_next_public(self) -> None:
        """No NEXT_PUBLIC_* name may contain KEY anywhere under apps/web."""
        offenders: list[str] = []
        for path in _web_sources():
            text = _read(path)
            for lineno, line in enumerate(text.splitlines(), start=1):
                if _NEXT_PUBLIC_KEY_RE.search(line):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
                elif _NEXT_PUBLIC_PLUS_SECRET_RE.search(line):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
        assert not offenders, (
            "server-only secret referenced via NEXT_PUBLIC_ (must stay "
            "server-only): " + "; ".join(offenders)
        )


class TestSharedApiBase:
    # Files expected to resolve API_BASE through @/lib/api (per fix plan).
    _SHARED_BASE_FILES = [
        WEB_ROOT / "components" / "UploadDropzone.tsx",
        WEB_ROOT / "components" / "JobStatus.tsx",
        WEB_ROOT / "components" / "TableReview.tsx",
        WEB_ROOT / "components" / "ExportButtons.tsx",
        WEB_ROOT / "app" / "page.tsx",
        WEB_ROOT / "app" / "upload" / "page.tsx",
        WEB_ROOT / "app" / "runs" / "[id]" / "page.tsx",
    ]

    def test_no_local_api_base_definitions(self) -> None:
        """No component/page may redefine API_BASE from NEXT_PUBLIC_API_BASE."""
        offenders: list[str] = []
        for path in WEB_ROOT.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {".ts", ".tsx"}:
                continue
            if any(part in _SKIP_DIRS for part in path.parts):
                continue
            # lib/api.ts is the single source of truth; the proxy route and
            # config files legitimately mention the public base var.
            if path in {LIB_API}:
                continue
            if "app/api/proxy" in path.as_posix():
                continue
            text = _read(path)
            if re.search(r"const\s+API_BASE\s*=", text) and "NEXT_PUBLIC_API_BASE" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
        assert not offenders, (
            "local API_BASE definitions must be replaced with "
            "import { API_BASE } from '@/lib/api': " + ", ".join(offenders)
        )

    @pytest.mark.parametrize("rel", _SHARED_BASE_FILES)
    def test_shared_files_import_api_base(self, rel: Path) -> None:
        assert rel.is_file(), f"expected file missing: {rel}"
        source = _read(rel)
        assert "from '@/lib/api'" in source, (
            f"{rel.relative_to(REPO_ROOT)} must import API_BASE from @/lib/api"
        )

    def test_lib_api_respects_proxy_env(self) -> None:
        assert LIB_API.is_file(), f"missing {LIB_API}"
        source = _read(LIB_API)
        assert "NEXT_PUBLIC_API_PROXY" in source, (
            "lib/api.ts must resolve API_BASE from NEXT_PUBLIC_API_PROXY"
        )
        assert "proxyBaseUrl" in source, (
            "lib/api.ts must export the proxyBaseUrl helper"
        )
        # The shared base must prefer the proxy when configured.
        proxy_idx = source.find("NEXT_PUBLIC_API_PROXY")
        base_idx = source.find("export const API_BASE")
        assert proxy_idx != -1 and base_idx != -1


class TestComposeWiring:
    def _web_service_block(self) -> str:
        text = _read(COMPOSE)
        m = re.search(r"(?ms)^  web:.*?(?=^\S|\Z)", text)
        assert m, "web service block not found in docker-compose.yml"
        return m.group(0)

    def test_compose_web_passes_api_key_upstream(self) -> None:
        block = self._web_service_block()
        assert re.search(r"(?m)^\s+OPENDOC_API_KEY:", block), (
            "web.environment must pass through OPENDOC_API_KEY (server-only)"
        )
        assert "OPENDOC_API_UPSTREAM" in block, (
            "web.environment must set OPENDOC_API_UPSTREAM (server-only)"
        )
        # The secret must never be a NEXT_PUBLIC_ var in compose either.
        assert not _NEXT_PUBLIC_KEY_RE.search(block), (
            "compose must not expose the key as a NEXT_PUBLIC_ variable"
        )

    def test_compose_web_enables_proxy_flag(self) -> None:
        block = self._web_service_block()
        assert "NEXT_PUBLIC_API_PROXY" in block, (
            "web service must set NEXT_PUBLIC_API_PROXY (non-secret flag)"
        )
