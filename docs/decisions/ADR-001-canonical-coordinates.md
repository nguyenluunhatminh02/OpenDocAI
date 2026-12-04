# ADR-001 — One canonical coordinate frame

- **Status:** Accepted
- **Date:** 2026-12-04
- **Context:** Master Plan §11.3/§11.4 had two coordinate field names
  (`coordinate_system` on page, `coordinate_space` on bbox) and no way to
  invert render/rotation/deskew transforms, which would misplace overlays on
  exactly the rotated/skewed scans this product targets.

## Decision

1. There is exactly one bbox frame: **CropBox-relative points, origin top-left,
   y down**. `Page.width` / `Page.height` are the *rotated* CropBox dimensions.
2. Every bbox uses the single field name `coordinate_space` (+ `origin`).
   Normalized boxes (`normalized_0_1`) denormalize with `width`/`height`.
3. Page records `bbox_reference`, `render_dpi`, `applied_rotation_deg`,
   `deskew_angle_deg` so any transform can be inverted.
4. Adapters invert all transforms (render scale, rotation, deskew, CropBox
   offset) **before** writing bbox. Raw engine boxes, if kept, go in
   `attributes.raw_bbox`.

## Consequences

- Overlay/review/evidence features get boxes that line up on rotated and
  skewed pages.
- Contract test required: `/Rotate 90` page + normalized→points conversion
  stays within page bounds.
- Cost: every adapter must know its page transform; slight extra work per engine.

## Alternatives rejected

- **Keep raw engine coordinates and transform in the UI.** Rejected: every
  consumer (export, crop, RAG citation) would repeat the same math and drift.
- **Store both frames per bbox.** Rejected for MVP: doubles payload and invites
  inconsistency; `attributes.raw_bbox` covers the rare debugging need.
