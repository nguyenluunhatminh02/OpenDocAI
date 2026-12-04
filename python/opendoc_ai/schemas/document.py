"""Canonical document schema (v1.0).

Contract rules that matter (see Master Plan §11):

- There is exactly ONE bbox frame: CropBox-relative points, origin top-left,
  y pointing down. ``width``/``height`` on a Page are the *rotated* CropBox
  dimensions, so a normalized bbox can always be denormalized with them.
- Every bbox carries the same field name ``coordinate_space`` and ``origin``.
- Adapters must invert render/rotation/deskew transforms before writing a bbox.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class ElementType(str, Enum):
    title = "title"
    section_heading = "section_heading"
    paragraph = "paragraph"
    list = "list"
    list_item = "list_item"
    table = "table"
    table_row = "table_row"
    table_cell = "table_cell"
    figure = "figure"
    image = "image"
    caption = "caption"
    formula = "formula"
    header = "header"
    footer = "footer"
    footnote = "footnote"
    page_number = "page_number"
    key_value = "key_value"
    unknown = "unknown"


class CoordinateSpace(str, Enum):
    normalized_0_1 = "normalized_0_1"
    page_points_top_left = "page_points_top_left"


class Origin(str, Enum):
    top_left = "top_left"


class BBox(BaseModel):
    """A bounding box in one documented coordinate space."""

    x0: float
    y0: float
    x1: float
    y1: float
    coordinate_space: CoordinateSpace = CoordinateSpace.normalized_0_1
    origin: Origin = Origin.top_left

    @model_validator(mode="after")
    def _check_bounds_and_order(self) -> "BBox":
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError(
                f"bbox must satisfy x1>=x0 and y1>=y0, got {self.as_tuple()}"
            )
        if self.coordinate_space is CoordinateSpace.normalized_0_1:
            for name, value in zip(("x0", "y0", "x1", "y1"), self.as_tuple()):
                if not (0.0 <= value <= 1.0):
                    raise ValueError(
                        f"{name}={value} is outside [0, 1] for normalized_0_1 bbox"
                    )
        return self

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)


class Confidence(BaseModel):
    value: float | None = None
    kind: str = "engine_score"
    calibrated: bool = False

    @field_validator("value")
    @classmethod
    def _in_range(cls, value: float | None) -> float | None:
        if value is not None and not (0.0 <= value <= 1.0):
            raise ValueError(f"confidence value must be in [0, 1], got {value}")
        return value


class Provenance(BaseModel):
    engine: str
    model: str | None = None
    page_number: int
    source_region_id: str | None = None


class TableCell(BaseModel):
    row: int
    column: int
    row_span: int = 1
    column_span: int = 1
    text: str = ""
    bbox: BBox | None = None


class Element(BaseModel):
    id: str
    type: ElementType
    text: str = ""
    reading_order: int
    bbox: BBox
    confidence: Confidence | None = None
    provenance: Provenance
    parent_id: str | None = None
    children: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)

    # Table-specific (only set when type == table). Keeping these optional
    # avoids forcing every element to carry table structure.
    row_count: int | None = None
    column_count: int | None = None
    cells: list[TableCell] | None = None
    header_rows: list[int] | None = None
    structure_status: str | None = None  # full | partial | none
    html_artifact: str | None = None


class Page(BaseModel):
    page_number: int
    width: float
    height: float
    bbox_reference: str = "crop_box"
    coordinate_space: CoordinateSpace = CoordinateSpace.page_points_top_left
    rendered_image_key: str | None = None
    render_dpi: int | None = None
    applied_rotation_deg: int = 0
    deskew_angle_deg: float = 0.0
    elements: list[Element] = Field(default_factory=list)


class DocumentMeta(BaseModel):
    id: str
    source_name: str
    mime_type: str
    sha256: str
    page_count: int
    languages: list[str] = Field(default_factory=list)


class Processing(BaseModel):
    processing_run_id: str
    engine: str
    engine_version: str
    pipeline_profile: str = "balanced-v1"
    model_versions: dict[str, str] = Field(default_factory=dict)
    started_at: datetime
    completed_at: datetime | None = None


class Warning(BaseModel):
    code: str
    message: str
    page_number: int | None = None


class Artifact(BaseModel):
    artifact_type: str
    object_key: str
    mime_type: str
    size_bytes: int | None = None
    checksum: str | None = None


class CanonicalDocument(BaseModel):
    schema_version: str = "1.0"
    document: DocumentMeta
    processing: Processing
    pages: list[Page] = Field(default_factory=list)
    warnings: list[Warning] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def _schema_version_is_string(cls, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise ValueError("schema_version must be a non-empty string, e.g. '1.0'")
        return value
