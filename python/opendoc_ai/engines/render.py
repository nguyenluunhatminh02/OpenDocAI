"""Page rendering to PNG (Master Plan §10.2 Stage D).

Records the DPI and rotation so bboxes can be inverted back to canonical
page coordinates.
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf


@dataclass(frozen=True)
class RenderedPage:
    page_number: int
    png_bytes: bytes
    dpi: int
    width_px: int
    height_px: int
    applied_rotation_deg: int


def render_page(page: pymupdf.Page, *, dpi: int = 200) -> RenderedPage:
    zoom = dpi / 72.0
    matrix = pymupdf.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=matrix, alpha=False)
    return RenderedPage(
        page_number=page.number + 1,
        png_bytes=pix.tobytes("png"),
        dpi=dpi,
        width_px=pix.width,
        height_px=pix.height,
        applied_rotation_deg=int(page.rotation),
    )
