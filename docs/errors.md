# Error log

Every real error, appended. Symptom → Cause → Fix. This file becomes more
valuable than the code over time.

---

## 2026-12-04 — `pytest.raises` did not raise

**Symptom**
`Failed: DID NOT RAISE ValidationError` in `test_confidence_out_of_range_rejected`.

**Cause**
The `with pytest.raises(...)` block contained a harmless `BBox(...).model_validate(...)`
sanity call before the real failing call. The block exits only on the *first*
exception; the placeholder call never raised, so the real call was never reached
the way I intended.

**Fix**
Put only the failing statement inside `pytest.raises`. Removed the sanity call.

---

## 2026-12-04 — rotated bbox would have been offset (caught before shipping)

**Symptom**
On a `/Rotate 90` page, a naive overlay would be placed near the top-left
instead of the right edge.

**Cause**
PyMuPDF text bboxes are in the unrotated page frame; the rendered/visible page
is the rotated CropBox. Writing the raw bbox into a normalized frame mixes
two coordinate systems.

**Fix**
`_bbox_from_rect` applies `page.rotation_matrix` and divides by `page.rect`
(rotated) dimensions. Regression test: `test_rotation_is_inverted_into_rotated_frame`.
