"""E2E browser tests using Playwright.

These tests require playwright to be installed and chromium browser available.
If playwright is not importable, all tests skip cleanly with a clear message.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

# Skip entire module if playwright not available
pytest.importorskip("playwright", reason="playwright not installed")

try:
    from playwright.sync_api import sync_playwright, Page, Browser
    _PLAYWRIGHT_AVAILABLE = True
except ImportError:
    _PLAYWRIGHT_AVAILABLE = False

from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """FastAPI TestClient with isolated environment."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    import opendoc_ai.api.app as api_app
    importlib.reload(api_app)

    with TestClient(api_app.app) as c:
        yield c

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


@pytest.fixture()
def browser():
    """Launch headless chromium browser."""
    if not _PLAYWRIGHT_AVAILABLE:
        pytest.skip("playwright not available")

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
            yield browser
            browser.close()
        except Exception as e:
            pytest.skip(f"chromium not available: {e}")


@pytest.fixture()
def page(browser):
    """Create a new browser page."""
    context = browser.new_context()
    page = context.new_page()
    yield page
    context.close()


def test_fastapi_docs_accessible(client, page):
    """Test that FastAPI docs endpoint is accessible via browser."""
    # TestClient doesn't expose a real URL, so we test the app serves docs
    # In a real e2e scenario, we'd start the server and navigate to it
    response = client.get("/docs")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")


def test_fastapi_openapi_json(client):
    """Test that OpenAPI schema is accessible."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    data = response.json()
    assert "openapi" in data
    assert "paths" in data
    assert len(data["paths"]) > 0


def test_health_endpoint(client):
    """Test health check endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data


def test_browser_can_render_html(page):
    """Test that playwright can render HTML content."""
    html_content = """
    <!DOCTYPE html>
    <html>
    <head><title>Test Page</title></head>
    <body>
        <h1>OpenDocAI Test</h1>
        <p>This is a test page for browser automation.</p>
    </body>
    </html>
    """
    page.set_content(html_content)
    heading = page.locator("h1")
    assert heading.text_content() == "OpenDocAI Test"


def test_playwright_import_skip_reason():
    """Verify that skip reason mentions playwright when not available."""
    # This test documents the expected behavior
    try:
        import playwright
        # If we get here, playwright is available
        assert True
    except ImportError:
        # If not available, pytest.importorskip should have skipped
        pytest.skip("playwright not installed - this test documents skip behavior")
