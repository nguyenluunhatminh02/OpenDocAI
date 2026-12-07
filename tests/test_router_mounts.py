"""WIRE-2: QA / RAG / feedback routers + classify are mounted on ``api.app``.

Asserts that every new path is reachable from the shared control-plane app
(``opendoc_ai.api.app.app``), then runs a real end-to-end smoke:

    upload fixture PDF -> drain worker -> classify -> index -> search -> questions

Everything runs offline (no ``OPENDOC_LLM_PROVIDER``): QA answers with the
extractive method and classification uses the rules path.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).parent / "fixtures"

# (method, path) pairs that must exist on the app after WIRE-2.
EXPECTED_ROUTES = {
    ("POST", "/api/v1/runs/{run_id}/questions"),
    ("GET", "/api/v1/runs/{run_id}/classifications"),
    ("POST", "/api/v1/runs/{run_id}/classify"),
    ("POST", "/api/v1/search"),
    ("POST", "/api/v1/documents/{document_id}/index"),
    ("POST", "/api/v1/runs/{run_id}/feedback"),
    ("GET", "/api/v1/runs/{run_id}/feedback"),
}


def _iter_routes(routes):
    """Yield route objects, descending into include_router wrappers.

    Starlette may keep included routers as wrapper objects (no ``path``)
    with the original ``APIRouter`` attached; walk both shapes so the
    assertion checks real endpoints, not just top-level registrations.
    """
    for route in routes:
        if getattr(route, "path", None):
            yield route
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _iter_routes(getattr(inner, "routes", []))


def _route_pairs(app) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for route in _iter_routes(app.routes):
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None) or set()
        if not path:
            continue
        for method in methods:
            pairs.add((str(method).upper(), path))
    return pairs


@pytest.fixture()
def api_app():
    """Freshly imported control-plane app (module-level wiring only)."""
    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    return api_app.app


@pytest.fixture()
def client(isolated_env, monkeypatch):
    """TestClient over the reloaded control-plane app with a fresh DB."""
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)
    monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

    import opendoc_ai.api.app as api_app

    importlib.reload(api_app)
    with TestClient(api_app.app) as test_client:
        yield test_client


def test_new_routers_are_mounted(api_app):
    pairs = _route_pairs(api_app)
    missing = sorted(EXPECTED_ROUTES - pairs)
    assert not missing, f"routes missing from api.app: {missing}"


def test_existing_routes_still_present(api_app):
    """Mounting must not shadow the pre-existing control-plane routes."""
    pairs = _route_pairs(api_app)
    for expected in (
        ("GET", "/healthz"),
        ("POST", "/api/v1/documents"),
        ("GET", "/api/v1/runs/{run_id}"),
        ("GET", "/api/v1/runs/{run_id}/result"),
        ("POST", "/api/v1/runs/{run_id}/review"),
    ):
        assert expected in pairs, f"pre-existing route lost: {expected}"


def _upload(client, name: str = "simple.pdf") -> dict:
    data = (FIXTURES / name).read_bytes()
    resp = client.post(
        "/api/v1/documents",
        files={"file": (name, data, "application/pdf")},
    )
    assert resp.status_code == 202, resp.text
    return resp.json()


def _drain_worker(max_jobs: int = 5) -> None:
    from opendoc_ai.config import get_settings
    from opendoc_ai.storage.local import LocalObjectStore
    from opendoc_ai.workers.worker import process_one

    store = LocalObjectStore(get_settings().data_dir / "objects")
    for _ in range(max_jobs):
        if not process_one(store):
            break


def test_smoke_classify_index_search_questions(client):
    """Real fixture run: classify, index, search, and ask a question."""
    body = _upload(client)
    run_id = body["processing_run_id"]
    doc_id = body["document_id"]
    _drain_worker()

    status = client.get(f"/api/v1/runs/{run_id}").json()
    assert status["status"] in ("succeeded", "review_required"), status

    # 1) classify (rules path, offline) + persistence visible via GET.
    classified = client.post(f"/api/v1/runs/{run_id}/classify")
    assert classified.status_code == 200, classified.text
    payload = classified.json()
    assert payload["document_id"] == doc_id
    assert payload["run_id"] == run_id
    assert payload["method"] == "rules"
    assert payload["doc_type"] in {
        "invoice",
        "receipt",
        "contract",
        "report",
        "form",
        "id_card",
        "other",
    }
    assert 0.0 <= payload["confidence"] <= 1.0
    assert isinstance(payload["evidence"], list)

    stored = client.get(f"/api/v1/runs/{run_id}/classifications")
    assert stored.status_code == 200, stored.text
    stored_body = stored.json()
    assert stored_body["total"] >= 1
    assert any(
        item["classification_id"] == payload["classification_id"]
        for item in stored_body["items"]
    )

    # 2) index the document's completed runs.
    indexed = client.post(f"/api/v1/documents/{doc_id}/index")
    assert indexed.status_code == 202, indexed.text
    assert indexed.json()["indexed_chunks"] >= 1

    # 3) workspace-scoped search over the fresh index.
    search = client.post("/api/v1/search", json={"query": "Hello OpenDoc"})
    assert search.status_code == 200, search.text
    hits = search.json()["hits"]
    assert hits, "expected at least one search hit for fixture text"
    assert any("Hello" in hit["text"] for hit in hits)

    # 4) extractive QA (OPENDOC_LLM_PROVIDER unset -> no network).
    asked = client.post(
        f"/api/v1/runs/{run_id}/questions",
        json={"question": "What does the document say?"},
    )
    assert asked.status_code == 200, asked.text
    answer = asked.json()
    assert answer["method"] == "extractive"
    assert answer["answer"]
    assert isinstance(answer["evidence"], list)

    # 5) feedback write + read on the same run.
    saved = client.post(
        f"/api/v1/runs/{run_id}/feedback",
        json={"corrections": [{"field_name": "title", "new_value": "Hello"}]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["saved"] == 1

    listed = client.get(f"/api/v1/runs/{run_id}/feedback")
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["corrections"]) == 1


def test_classify_not_ready_before_processing(client):
    """A queued run with no canonical artifact must answer 409, not 500."""
    body = _upload(client)
    run_id = body["processing_run_id"]

    resp = client.post(f"/api/v1/runs/{run_id}/classify")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] in ("CONFLICT", "RESULT_NOT_READY")
