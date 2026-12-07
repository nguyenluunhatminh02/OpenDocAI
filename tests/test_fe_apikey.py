"""FE-apikey regression tests: browser UI must never hold the backend secret.

The fix under test routes every browser API call through the same-origin
Next.js catch-all proxy (``apps/web/app/api/proxy/[...path]/route.ts``),
which injects ``X-API-Key`` from the **server-only** ``OPENDOC_API_KEY``
environment variable.  These tests are pure filesystem/static analysis (no
node, no network) and are written so that reverting the FE-apikey fix makes
them fail:

* the catch-all proxy route exists and hardens header/path handling;
* ``next.config.mjs`` exposes only the non-secret ``NEXT_PUBLIC_API_PROXY``
  flag (never the secret);
* no client source ever sets ``X-API-Key`` or references ``OPENDOC_API_KEY``
  as a value it could ship to the browser;
* every UI call site resolves URLs through the shared ``API_BASE`` from
  ``@/lib/api`` (which prefers the proxy prefix when configured);
* docker-compose wires the server-only vars into the ``web`` service;
* ``.env.example`` / ``docs/guides/api.md`` document the wiring.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "apps" / "web"
PROXY_ROUTE = WEB_ROOT / "app" / "api" / "proxy" / "[...path]" / "route.ts"
LIB_API = WEB_ROOT / "lib" / "api.ts"
NEXT_CONFIG = WEB_ROOT / "next.config.mjs"
COMPOSE = REPO_ROOT / "docker-compose.yml"
WEB_ENV_EXAMPLE = WEB_ROOT / ".env.example"
ROOT_ENV_EXAMPLE = REPO_ROOT / ".env.example"
API_DOCS = REPO_ROOT / "docs" / "guides" / "api.md"

# Build artefacts / dependencies — never scanned.
_SKIP_DIRS = {"node_modules", ".next", "dist", "build", "__pycache__", ".git"}

# Call sites that must resolve their base URL through @/lib/api.
_SHARED_BASE_FILES = [
    WEB_ROOT / "components" / "UploadDropzone.tsx",
    WEB_ROOT / "components" / "JobStatus.tsx",
    WEB_ROOT / "components" / "TableReview.tsx",
    WEB_ROOT / "components" / "ExportButtons.tsx",
    WEB_ROOT / "app" / "page.tsx",
    WEB_ROOT / "app" / "upload" / "page.tsx",
    WEB_ROOT / "app" / "runs" / "[id]" / "page.tsx",
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _web_ts_sources() -> list[Path]:
    files: list[Path] = []
    for path in WEB_ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".ts", ".tsx"}:
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        files.append(path)
    return files


class TestProxyRouteHardening:
    """The catch-all route is the only place the secret touches the wire."""

    def test_route_exists(self) -> None:
        assert PROXY_ROUTE.is_file(), (
            f"missing server-only proxy route handler at {PROXY_ROUTE}"
        )

    def test_runtime_is_nodejs_and_dynamic(self) -> None:
        source = _read(PROXY_ROUTE)
        assert re.search(r"export\s+const\s+runtime\s*=\s*['\"]nodejs['\"]", source), (
            "proxy route must run on the nodejs runtime to read process.env"
        )
        assert re.search(
            r"export\s+const\s+dynamic\s*=\s*['\"]force-dynamic['\"]", source
        ), "proxy route must be force-dynamic (never statically optimised)"

    def test_reads_server_only_env_and_injects_header(self) -> None:
        source = _read(PROXY_ROUTE)
        assert "process.env.OPENDOC_API_KEY" in source
        assert "process.env.OPENDOC_API_UPSTREAM" in source
        # The secret must actually be attached to the upstream request.
        assert re.search(r"headers\.set\(\s*['\"]X-API-Key['\"]", source), (
            "proxy must inject X-API-Key from the server-only secret"
        )

    def test_default_upstream_is_localhost(self) -> None:
        source = _read(PROXY_ROUTE)
        assert "http://localhost:8000" in source, (
            "proxy must default OPENDOC_API_UPSTREAM to http://localhost:8000"
        )

    def test_client_supplied_api_key_is_stripped(self) -> None:
        """A browser must never be able to choose (or override) the key."""
        source = _read(PROXY_ROUTE)
        # x-api-key must be in the request-header strip set so a client-supplied
        # value is dropped before the server-side secret is injected.
        m = re.search(
            r"REQUEST_STRIP\s*=\s*new\s+Set\(\[(.*?)\]\)", source, re.DOTALL
        )
        assert m, "route must define a REQUEST_STRIP header set"
        assert "'x-api-key'" in m.group(1) or '"x-api-key"' in m.group(1), (
            "REQUEST_STRIP must drop client-supplied x-api-key"
        )

    def test_response_framing_headers_stripped(self) -> None:
        source = _read(PROXY_ROUTE)
        m = re.search(
            r"RESPONSE_STRIP\s*=\s*new\s+Set\(\[(.*?)\]\)", source, re.DOTALL
        )
        assert m, "route must define a RESPONSE_STRIP header set"
        body = m.group(1)
        for header in ("content-length", "content-encoding", "connection"):
            assert header in body, f"RESPONSE_STRIP must drop {header}"

    def test_all_http_methods_forwarded(self) -> None:
        source = _read(PROXY_ROUTE)
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            assert re.search(rf"\bexport\s+const\s+{method}\b", source), (
                f"proxy route must export a {method} handler"
            )

    def test_path_traversal_is_rejected(self) -> None:
        """``..`` / embedded separators must never escape the proxied tree."""
        source = _read(PROXY_ROUTE)
        assert "buildTarget" in source, "route must build/validate the target URL"
        # The guard itself: refuse '..' segments and embedded path separators.
        assert re.search(r"seg\s*===\s*['\"]\\.\\.['\"]", source) or (
            "'..'" in source and "includes('/')" in source
        ), "route must reject '..' path segments"
        assert "includes('\\\\')" in source or 'includes("\\\\")' in source, (
            "route must reject backslash path separators"
        )
        # Empty / malformed paths must 400 rather than proxy blindly.
        assert "invalid_proxy_path" in source, (
            "invalid paths must return 400 invalid_proxy_path"
        )

    def test_secret_is_never_echoed_to_client(self) -> None:
        """The only apiKey use is headers.set — never a Response body/JSON."""
        source = _read(PROXY_ROUTE)
        uses = re.findall(r"\bapiKey\b", source)
        # Declared once from process.env, consumed once by headers.set.
        assert len(uses) <= 3, (
            f"apiKey referenced {len(uses)} times; it must only be read and "
            "set on the upstream request, never returned to the client"
        )
        assert "headers.set('X-API-Key', apiKey)" in source.replace('"', "'")


class TestNoSecretInClientBundle:
    def test_next_config_exposes_proxy_flag_only(self) -> None:
        assert NEXT_CONFIG.is_file(), f"missing {NEXT_CONFIG}"
        source = _read(NEXT_CONFIG)
        assert "NEXT_PUBLIC_API_PROXY" in source, (
            "next.config.mjs must pass through NEXT_PUBLIC_API_PROXY"
        )
        # Empty default preserves direct mode for deployments without proxy.
        assert re.search(
            r"NEXT_PUBLIC_API_PROXY\s*:\s*process\.env\.NEXT_PUBLIC_API_PROXY\s*\|\|\s*['\"]['\"]",
            source,
        ), "NEXT_PUBLIC_API_PROXY must default to '' (direct mode fallback)"
        # The server-only secret must NEVER be inlined into the client bundle.
        assert "OPENDOC_API_KEY" not in source, (
            "next.config.mjs must not reference OPENDOC_API_KEY "
            "(it would be baked into the browser bundle)"
        )

    def test_no_client_code_sets_api_key_header(self) -> None:
        """Only the server-side proxy route may set X-API-Key."""
        offenders: list[str] = []
        for path in _web_ts_sources():
            if path == PROXY_ROUTE:
                continue
            text = _read(path)
            # Ignore prose in comments that merely mention the header name.
            for lineno, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith("//") or stripped.startswith("*"):
                    continue
                if re.search(r"setRequestHeader\s*\(\s*['\"]X-API-Key", line) or re.search(
                    r"headers\.set\s*\(\s*['\"]X-API-Key", line
                ):
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}:{lineno}: {stripped}"
                    )
        assert not offenders, (
            "client code must never set X-API-Key (proxy injects it "
            "server-side): " + "; ".join(offenders)
        )

    def test_no_next_public_secret_anywhere(self) -> None:
        next_public_key = re.compile(r"NEXT_PUBLIC_[A-Z0-9_]*KEY")
        offenders: list[str] = []
        for path in WEB_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in _SKIP_DIRS for part in path.parts):
                continue
            if path.suffix.lower() not in {
                ".ts", ".tsx", ".mjs", ".js", ".jsx", ".json", ".md", ".example", ".txt",
            }:
                continue
            for lineno, line in enumerate(
                _read(path).splitlines(), start=1
            ):
                if next_public_key.search(line):
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}"
                    )
        assert not offenders, (
            "NEXT_PUBLIC_* must never carry a key name: " + "; ".join(offenders)
        )

    def test_web_env_example_does_not_assign_secret(self) -> None:
        """apps/web/.env.example may document the vars but never assign them."""
        assert WEB_ENV_EXAMPLE.is_file(), f"missing {WEB_ENV_EXAMPLE}"
        source = _read(WEB_ENV_EXAMPLE)
        assert "NEXT_PUBLIC_API_PROXY" in source, (
            "apps/web/.env.example must document NEXT_PUBLIC_API_PROXY"
        )
        # No active (uncommented) assignment of the server-only secret.
        for lineno, line in enumerate(source.splitlines(), start=1):
            if line.lstrip().startswith("#"):
                continue
            assert not re.match(r"\s*OPENDOC_API_KEY\s*=", line), (
                f"{WEB_ENV_EXAMPLE.name}:{lineno} must not assign OPENDOC_API_KEY "
                "(server-only; belongs in root .env)"
            )
            assert not re.match(r"\s*OPENDOC_API_UPSTREAM\s*=", line), (
                f"{WEB_ENV_EXAMPLE.name}:{lineno} must not assign "
                "OPENDOC_API_UPSTREAM (server-only)"
            )

    def test_root_env_example_documents_upstream(self) -> None:
        assert ROOT_ENV_EXAMPLE.is_file(), f"missing {ROOT_ENV_EXAMPLE}"
        source = _read(ROOT_ENV_EXAMPLE)
        assert re.search(r"(?m)^\s*OPENDOC_API_KEY\s*=", source), (
            "root .env.example must document OPENDOC_API_KEY"
        )
        assert re.search(r"(?m)^\s*OPENDOC_API_UPSTREAM\s*=", source), (
            "root .env.example must document OPENDOC_API_UPSTREAM "
            "(server-only proxy target)"
        )


class TestSharedApiBaseRouting:
    def test_lib_api_prefers_proxy_prefix(self) -> None:
        assert LIB_API.is_file(), f"missing {LIB_API}"
        source = _read(LIB_API)
        assert "NEXT_PUBLIC_API_PROXY" in source
        assert re.search(r"export\s+function\s+proxyBaseUrl", source), (
            "lib/api.ts must export proxyBaseUrl()"
        )
        # API_BASE must resolve proxy first, then fall back to the direct base.
        m = re.search(
            r"export\s+const\s+API_BASE\s*=\s*(.+?);", source, re.DOTALL
        )
        assert m, "lib/api.ts must export API_BASE"
        expr = m.group(1)
        assert "proxyBaseUrl()" in expr, (
            "API_BASE must prefer the same-origin proxy prefix"
        )
        assert "NEXT_PUBLIC_API_BASE" in expr, (
            "API_BASE must keep the direct-mode fallback"
        )

    def test_every_call_site_uses_shared_base(self) -> None:
        for rel in _SHARED_BASE_FILES:
            assert rel.is_file(), f"expected file missing: {rel}"
            source = _read(rel)
            assert "from '@/lib/api'" in source, (
                f"{rel.relative_to(REPO_ROOT)} must import API_BASE from @/lib/api"
            )
            # The actual request URLs must be built from API_BASE, not a
            # hardcoded origin or a fresh NEXT_PUBLIC_API_BASE read.
            assert re.search(r"\$\{API_BASE\}", source), (
                f"{rel.relative_to(REPO_ROOT)} must build request URLs from "
                "API_BASE so they flow through /api/proxy when configured"
            )

    def test_upload_dropzone_posts_through_base(self) -> None:
        """UploadDropzone must use the three-step upload flow (session → PUT bytes → complete)
        and all URLs must be built from the shared API_BASE."""
        source = _read(WEB_ROOT / "components" / "UploadDropzone.tsx")
        # Step 1: create upload session
        assert re.search(
            r"/api/v1/documents/upload-session",
            source,
        ), "UploadDropzone must POST to /api/v1/documents/upload-session (step 1)"
        # Step 2: PUT bytes via XHR
        assert re.search(
            r"xhr\.open\(\s*['\"]PUT['\"]",
            source,
        ), "UploadDropzone must PUT bytes via XHR (step 2)"
        # Step 3: complete upload
        assert re.search(
            r"/api/v1/uploads/.*?/complete",
            source,
        ), "UploadDropzone must POST to /api/v1/uploads/{id}/complete (step 3)"
        # All URLs must use API_BASE
        assert "${API_BASE}" in source, (
            "UploadDropzone must build request URLs from API_BASE"
        )

    def test_upload_page_handles_relative_proxy_urls(self) -> None:
        """Relative /api/proxy upload_urls must be prefixed with API_BASE."""
        source = _read(WEB_ROOT / "app" / "upload" / "page.tsx")
        assert re.search(r"/\^https\?:\\/\\//i", source) or re.search(
            r"test\(\s*uploadUrl\s*\)", source
        ), "upload page must detect absolute vs relative upload_url"
        assert "${API_BASE}${uploadUrl}" in source, (
            "relative upload_url must be resolved against API_BASE "
            "(the same-origin /api/proxy prefix)"
        )

    def test_no_local_api_base_redefinition(self) -> None:
        offenders: list[str] = []
        for path in _web_ts_sources():
            if path == LIB_API or "app/api/proxy" in path.as_posix():
                continue
            text = _read(path)
            if re.search(r"const\s+API_BASE\s*=", text) and "NEXT_PUBLIC_API_BASE" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
        assert not offenders, (
            "local API_BASE definitions must be replaced with "
            "import { API_BASE } from '@/lib/api': " + ", ".join(offenders)
        )


class TestComposeAndDocsWiring:
    def _web_block(self) -> str:
        text = _read(COMPOSE)
        m = re.search(r"(?ms)^  web:.*?(?=^\S|\Z)", text)
        assert m, "web service block not found in docker-compose.yml"
        return m.group(0)

    def test_compose_web_server_only_vars(self) -> None:
        block = self._web_block()
        assert re.search(r"(?m)^\s+OPENDOC_API_KEY\s*:", block), (
            "web.environment must pass through OPENDOC_API_KEY (server-only)"
        )
        assert "OPENDOC_API_UPSTREAM" in block, (
            "web.environment must set OPENDOC_API_UPSTREAM (server-only)"
        )
        # Inside compose the proxy targets the api container, not localhost.
        assert "http://api:8000" in block, (
            "web OPENDOC_API_UPSTREAM must default to http://api:8000 "
            "(the api service on the compose network)"
        )

    def test_compose_web_enables_proxy_by_default(self) -> None:
        block = self._web_block()
        assert re.search(
            r"NEXT_PUBLIC_API_PROXY\s*:\s*\$\{NEXT_PUBLIC_API_PROXY:-/api/proxy\}",
            block,
        ), (
            "web service must default NEXT_PUBLIC_API_PROXY to /api/proxy "
            "(same-origin proxy enabled out of the box)"
        )
        # The secret must never be exposed as a NEXT_PUBLIC_ var in compose.
        assert not re.search(r"NEXT_PUBLIC_[A-Z0-9_]*KEY", block), (
            "compose must not expose the key as a NEXT_PUBLIC_ variable"
        )

    def test_api_docs_browser_section(self) -> None:
        assert API_DOCS.is_file(), f"missing {API_DOCS}"
        source = _read(API_DOCS)
        assert "Browser UI authentication" in source, (
            "docs/guides/api.md must document Browser UI authentication"
        )
        for marker in (
            "/api/proxy",
            "OPENDOC_API_KEY",
            "OPENDOC_API_UPSTREAM",
            "NEXT_PUBLIC_API_PROXY",
            "X-API-Key",
        ):
            assert marker in source, (
                f"docs/guides/api.md browser-auth section must mention {marker}"
            )
        # The docs must state the secret is server-only / never NEXT_PUBLIC_.
        assert "server-only" in source.lower() or "never" in source.lower()
