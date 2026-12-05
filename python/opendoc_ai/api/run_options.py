"""Parse and validate per-run pipeline configuration overrides (FR-008).

The /process endpoint accepts an optional JSON body with pipeline options.
These are persisted to processing_runs.config_json and applied by the worker
when executing the run.
"""

from __future__ import annotations

from typing import Any


def parse_run_options(body: dict[str, Any] | None) -> dict[str, Any]:
    """Extract and validate pipeline override options from a request body.

    Accepted keys (all optional):
    - pipeline_profile: str (pipeline profile name)
    - enable_ocr: bool (enable/disable OCR)
    - render_dpi: int (DPI for page rendering, 72-600)
    - render_page_images: bool (persist rendered page images)

    Returns a dict containing only the valid keys that were present in the body.
    Invalid values are silently ignored (the worker will use defaults).
    """
    if not body:
        return {}

    options: dict[str, Any] = {}

    # pipeline_profile: any non-empty string
    if "pipeline_profile" in body:
        profile = body["pipeline_profile"]
        if isinstance(profile, str) and profile.strip():
            options["pipeline_profile"] = profile.strip()

    # enable_ocr: boolean
    if "enable_ocr" in body:
        enable_ocr = body["enable_ocr"]
        if isinstance(enable_ocr, bool):
            options["enable_ocr"] = enable_ocr

    # render_dpi: integer in reasonable range
    if "render_dpi" in body:
        dpi = body["render_dpi"]
        if isinstance(dpi, int) and 72 <= dpi <= 600:
            options["render_dpi"] = dpi

    # render_page_images: boolean
    if "render_page_images" in body:
        render_images = body["render_page_images"]
        if isinstance(render_images, bool):
            options["render_page_images"] = render_images

    return options
