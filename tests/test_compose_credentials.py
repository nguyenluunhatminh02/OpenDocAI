"""Credential / exposure checks for docker-compose.yml (read-only).

Parses compose with ``yaml.safe_load`` and asserts the desired security state:

* services ``api``, ``worker``, ``web`` exist;
* no literal weak password (``changeme`` / ``password`` / ``secret``) in
  environment values or credential-named fields — dollar-brace interpolation
  (e.g. ``${POSTGRES_PASSWORD:-}``) is allowed, since the real value comes
  from compose env substitution, not from the file;
* no ``docker.sock`` mount anywhere;
* ``api`` declares a healthcheck;
* ``worker`` publishes no host port.

Scope note: the ``db`` entrypoint shell guard compares against the literal
``"changeme"`` on purpose (fail-fast, §17.6) — that comparison is not a
configured credential, so this test only inspects ``environment`` values and
keys whose names look like secrets, never arbitrary command strings.

If a criterion does not currently hold, encode the DESIRED state here and
mark the test ``xfail(strict=False)`` with the criterion in the reason —
do not edit docker-compose.yml from this file.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip(
    "yaml", reason="PyYAML required to parse docker-compose.yml"
)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE = REPO_ROOT / "docker-compose.yml"

WEAK_LITERALS = frozenset({"changeme", "password", "secret"})
# Compose env substitution: ${VAR} / ${VAR:-default} / $VAR forms.
INTERPOLATION_RE = re.compile(r"\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*")
# Keys whose values are credentials even outside an `environment:` block.
CREDENTIAL_KEY_RE = re.compile(
    r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    """Parse docker-compose.yml once per module."""
    assert COMPOSE.is_file(), f"docker-compose.yml missing at {COMPOSE}"
    data = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "docker-compose.yml must parse to a mapping"
    return data


@pytest.fixture(scope="module")
def services(compose: dict[str, Any]) -> dict[str, Any]:
    svcs = compose.get("services")
    assert isinstance(svcs, dict) and svcs, "compose must declare a services mapping"
    return svcs


def _is_weak_literal(value: str) -> bool:
    """True when *value* is a weak literal NOT coming from env interpolation."""
    if INTERPOLATION_RE.search(value):
        return False  # dollar-brace (or $VAR) interpolation -> allowed
    return value.strip().lower() in WEAK_LITERALS


def _iter_credential_values(node: Any, path: str = "") -> list[tuple[str, str]]:
    """Return ``(path, value)`` for every credential-bearing string under *node*.

    Covers every string inside an ``environment`` mapping/list, plus any key
    whose name looks like a secret (``password``, ``token``, ...).
    """
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, val in node.items():
            key_s = str(key)
            child = f"{path}.{key_s}" if path else key_s
            if key_s.lower() == "environment":
                if isinstance(val, dict):
                    for ek, ev in val.items():
                        if isinstance(ev, str):
                            found.append((f"{child}.{ek}", ev))
                        elif ev is not None:
                            found.append((f"{child}.{ek}", str(ev)))
                elif isinstance(val, list):
                    for item in val:
                        if isinstance(item, str):
                            # list form: KEY=value
                            _, _, rhs = item.partition("=")
                            found.append((f"{child}[{item!r}]", rhs))
                continue
            if isinstance(val, str) and CREDENTIAL_KEY_RE.search(key_s):
                found.append((child, val))
                continue
            found.extend(_iter_credential_values(val, child))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            found.extend(_iter_credential_values(item, f"{path}[{i}]"))
    return found


def _walk_strings(node: Any, path: str = "") -> list[tuple[str, str]]:
    """Return ``(path, value)`` for every string nested under *node*."""
    found: list[tuple[str, str]] = []
    if isinstance(node, str):
        found.append((path, node))
    elif isinstance(node, dict):
        for key, val in node.items():
            key_s = str(key)
            child = f"{path}.{key_s}" if path else key_s
            found.extend(_walk_strings(val, child))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            found.extend(_walk_strings(item, f"{path}[{i}]"))
    return found


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestRequiredServices:
    def test_api_worker_web_exist(self, services: dict[str, Any]) -> None:
        for name in ("api", "worker", "web"):
            assert name in services, (
                f"service {name!r} missing from docker-compose.yml"
            )
            assert isinstance(services[name], dict), (
                f"service {name!r} must be a mapping"
            )


class TestNoLiteralWeakPasswords:
    def test_no_weak_literal_in_environment(self, services: dict[str, Any]) -> None:
        """No env value may be the literal ``changeme``/``password``/``secret``.

        Values coming from compose dollar-brace interpolation are fine — the
        real secret lives in the operator's environment / .env, not the file.
        """
        offenders: list[str] = []
        for svc_name, svc in services.items():
            if not isinstance(svc, dict):
                continue
            for path, value in _iter_credential_values(svc, svc_name):
                if _is_weak_literal(value):
                    offenders.append(f"{path} = {value!r}")
        assert not offenders, (
            "literal weak passwords found (use ${{VAR}} interpolation "
            "instead): " + "; ".join(offenders)
        )

    def test_postgres_password_is_interpolated(
        self, services: dict[str, Any]
    ) -> None:
        """db.POSTGRES_PASSWORD must be a dollar-brace interpolation, not a literal."""
        db = services.get("db")
        if not isinstance(db, dict):
            pytest.skip("db service not present")
        env = db.get("environment") or {}
        pwd = env.get("POSTGRES_PASSWORD") if isinstance(env, dict) else None
        assert isinstance(pwd, str), "db.environment.POSTGRES_PASSWORD missing"
        assert INTERPOLATION_RE.search(pwd), (
            "POSTGRES_PASSWORD must use ${{VAR}} interpolation, got literal "
            f"{pwd!r}"
        )


class TestNoDockerSockMount:
    def test_no_docker_sock_anywhere(self, services: dict[str, Any]) -> None:
        """No service may mount the host docker socket (container escape risk)."""
        hits = [
            f"{path} = {value!r}"
            for svc_name, svc in services.items()
            if isinstance(svc, dict)
            for path, value in _walk_strings(svc, svc_name)
            if "docker.sock" in value
        ]
        assert not hits, "docker.sock must not be mounted: " + "; ".join(hits)


class TestApiHealthcheck:
    def test_api_declares_healthcheck(self, services: dict[str, Any]) -> None:
        api = services["api"]
        hc = api.get("healthcheck")
        assert isinstance(hc, dict) and hc, "api must declare a healthcheck"
        test = hc.get("test")
        assert test, "api.healthcheck.test must be non-empty"


class TestWorkerNoHostPort:
    def test_worker_publishes_no_host_port(self, services: dict[str, Any]) -> None:
        """worker must not publish ports on the host (queue worker is internal)."""
        worker = services["worker"]
        ports = worker.get("ports")
        assert not ports, f"worker must not publish host ports, got ports={ports!r}"
        # `expose` stays inside the compose network and is not a host publish;
        # network_mode: host would bypass port publishing entirely — reject it.
        assert worker.get("network_mode") != "host", (
            "worker must not use network_mode: host"
        )
