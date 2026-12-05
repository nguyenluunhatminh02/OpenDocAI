
import pytest

@pytest.fixture(autouse=True)
def probe_state(request):
    yield
    try:
        import opendoc_ai.tables.extractor as m
        print(f"AFTER {request.node.name}: _HAS_PYMUPDF={m._HAS_PYMUPDF}")
    except Exception as e:
        print(f"AFTER {request.node.name}: error {e}")
