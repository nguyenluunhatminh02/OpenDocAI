# Learning log

One entry per working day. Three lines: **Learned / Blocked / Next**.
Reading this back each weekend is how you see real progress.

---

## 2026-12-04 — Milestone 0/1 slice

**Learned**
- PyMuPDF `get_text()` returns bboxes in the *unrotated* frame, but `page.rect`
  is the *rotated* CropBox. Fix: multiply by `page.rotation_matrix`, then
  normalize by `page.rect` size. Verified with a `/Rotate 90` fixture.
- Pydantic v2 `model_validator` is the right place for cross-field rules
  (bbox order + range depend on `coordinate_space`).

**Blocked** (and how it cleared)
- Wrote a test whose "setup" call did not raise, so the assertion failed.
  Lesson: a `pytest.raises` block must contain only the failing call.

**Next**
- Add a `DoclingEngine` behind the same `DocumentEngine` Protocol; assert it
  produces the identical canonical shape.
- Render page 1 to PNG and set `render_dpi` / `rendered_image_key`.
