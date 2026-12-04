"""Image preprocessing utilities for scanned pages (Master Plan §10.2 Stage D).

All helpers work on PNG ``bytes`` and return PNG ``bytes`` so they can be
chained without touching the filesystem. They rely on OpenCV (``cv2``) and
numpy. OpenCV is import-guarded: importing this module never fails when
``cv2`` is unavailable, but calling a function that needs it raises a clear
``RuntimeError``.

Design notes
------------
- ``to_grayscale`` and ``denoise`` intentionally keep a grayscale (8-bit)
  result. They do **not** binarize, which preserves thin strokes and
  Vietnamese diacritics.
- ``threshold_otsu`` is the only binarizing step and is opt-in, so the default
  pipeline never destroys faint strokes.
- ``estimate_skew_angle`` / ``deskew`` use a horizontal projection-profile
  search: rotating the ink mask so that text rows align maximises the variance
  of the row-wise ink sums. The angle that maximises that variance is, by
  construction, the correction angle applied by :func:`deskew`, which keeps the
  two functions consistent regardless of the underlying rotation convention.
"""

from __future__ import annotations

from typing import Final

import numpy as np

try:  # Optional heavy dependency — never fail at import time.
    import cv2
except ImportError:  # pragma: no cover - exercised only when cv2 is absent
    cv2 = None  # type: ignore[assignment]

_PNG_SIGNATURE: Final[bytes] = b"\x89PNG\r\n\x1a\n"
_DEFAULT_MAX_ANGLE: Final[float] = 10.0
# Downscale very large renders before the angle search; keeps deskew fast on
# 200 DPI A4 pages without hurting the sub-degree angle estimate.
_SEARCH_MAX_DIM: Final[int] = 1000


def _require_cv2() -> None:
    """Raise a helpful error when OpenCV is not installed."""
    if cv2 is None:
        raise RuntimeError(
            "OpenCV (cv2) is required for image preprocessing; "
            "install it with 'pip install opencv-python-headless'."
        )


def _decode_png(png_bytes: bytes) -> np.ndarray:
    """Decode PNG bytes into a numpy array (dtype uint8)."""
    _require_cv2()
    if not png_bytes:
        raise ValueError("empty image data")
    buffer = np.frombuffer(png_bytes, dtype=np.uint8)
    image = cv2.imdecode(buffer, cv2.IMREAD_UNCHANGED)
    if image is None:
        raise ValueError("could not decode image: not a valid PNG/JPEG payload")
    if image.dtype != np.uint8:
        # Normalise 16-bit sources to 8-bit so downstream ops behave.
        image = cv2.convertScaleAbs(image, alpha=255.0 / max(int(image.max()), 1))
    return image


def _encode_png(image: np.ndarray) -> bytes:
    """Encode a numpy array as PNG bytes."""
    _require_cv2()
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise ValueError("could not encode image as PNG")
    return buffer.tobytes()


def _as_gray(image: np.ndarray) -> np.ndarray:
    """Return a single-channel 8-bit grayscale view of ``image``."""
    if image.ndim == 2:
        return image
    channels = image.shape[2]
    if channels == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
    if channels == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if channels == 1:
        return image[:, :, 0]
    raise ValueError(f"unsupported channel count: {channels}")


def _ink_mask(gray: np.ndarray) -> np.ndarray:
    """Binary ink mask (ink=255) using Otsu, safe for mostly-white pages."""
    # Slight blur stabilises Otsu against scanner noise without eroding strokes.
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    _, mask = cv2.threshold(
        blurred, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
    )
    # If "ink" dominates the frame the polarity is likely inverted; flip it so
    # the projection profile still measures text rows rather than background.
    if mask.mean() > 127.5:
        mask = cv2.bitwise_not(mask)
    return mask


def _rotate(image: np.ndarray, angle_deg: float, *, expand: bool) -> np.ndarray:
    """Rotate ``image`` about its centre by ``angle_deg`` degrees."""
    _require_cv2()
    height, width = image.shape[:2]
    centre = (width / 2.0, height / 2.0)
    matrix = cv2.getRotationMatrix2D(centre, angle_deg, 1.0)

    if expand:
        cos = abs(matrix[0, 0])
        sin = abs(matrix[0, 1])
        new_w = int(round(height * sin + width * cos))
        new_h = int(round(height * cos + width * sin))
        matrix[0, 2] += new_w / 2.0 - centre[0]
        matrix[1, 2] += new_h / 2.0 - centre[1]
        size = (max(new_w, 1), max(new_h, 1))
    else:
        size = (width, height)

    border = 255 if image.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(
        image,
        matrix,
        size,
        flags=cv2.INTER_LINEAR if expand else cv2.INTER_NEAREST,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border,
    )


def _projection_score(mask: np.ndarray, angle_deg: float) -> float:
    """Variance of row-wise ink sums after rotating ``mask`` by ``angle_deg``."""
    rotated = _rotate(mask, angle_deg, expand=False)
    row_sums = rotated.sum(axis=1, dtype=np.float64)
    return float(row_sums.var())


def to_grayscale(png_bytes: bytes) -> bytes:
    """Convert a PNG image to an 8-bit grayscale PNG.

    No binarization is performed, so thin strokes and diacritics survive for
    later OCR. Alpha is dropped (composited via the standard gray conversion).
    """
    image = _decode_png(png_bytes)
    gray = _as_gray(image)
    return _encode_png(gray)


def estimate_skew_angle(
    png_bytes: bytes,
    *,
    max_angle: float = _DEFAULT_MAX_ANGLE,
    coarse_step: float = 1.0,
    fine_step: float = 0.1,
) -> float:
    """Estimate the rotation (degrees) needed to straighten a page.

    Returns a value in ``[-max_angle, max_angle]``. A positive value means the
    page should be rotated counter-clockwise by that many degrees to level the
    text rows (the exact sign follows OpenCV's rotation convention; feed the
    value straight into :func:`deskew`). Returns ``0.0`` for blank images.
    """
    _require_cv2()
    if max_angle <= 0:
        return 0.0

    image = _decode_png(png_bytes)
    gray = _as_gray(image)

    # Downscale for the search, remembering nothing else is needed afterwards.
    height, width = gray.shape[:2]
    scale = min(1.0, _SEARCH_MAX_DIM / float(max(height, width, 1)))
    if scale < 1.0:
        gray = cv2.resize(
            gray,
            (max(int(width * scale), 1), max(int(height * scale), 1)),
            interpolation=cv2.INTER_AREA,
        )

    mask = _ink_mask(gray)
    ink_fraction = float(mask.mean()) / 255.0
    if ink_fraction < 0.001 or ink_fraction > 0.999:
        # Essentially blank / solid frame: no reliable orientation cue.
        return 0.0

    coarse_angles = np.arange(-max_angle, max_angle + 1e-9, coarse_step)
    best_angle = max(coarse_angles, key=lambda a: _projection_score(mask, float(a)))

    fine_angles = np.arange(
        max(-max_angle, best_angle - coarse_step),
        min(max_angle, best_angle + coarse_step) + 1e-9,
        fine_step,
    )
    refined = max(fine_angles, key=lambda a: _projection_score(mask, float(a)))
    return round(float(refined), 3)


def deskew(
    png_bytes: bytes,
    max_angle: float = _DEFAULT_MAX_ANGLE,
) -> tuple[bytes, float]:
    """Straighten a page and return ``(png_bytes, applied_angle_deg)``.

    The canvas is expanded so no content is clipped. Pixels uncovered by the
    rotation are filled white. The returned angle equals the value from
    :func:`estimate_skew_angle` for the same image.
    """
    _require_cv2()
    angle = estimate_skew_angle(png_bytes, max_angle=max_angle)
    image = _decode_png(png_bytes)
    if abs(angle) < 1e-6:
        return _encode_png(image), 0.0
    rotated = _rotate(image, angle, expand=True)
    return _encode_png(rotated), angle


def denoise(png_bytes: bytes) -> bytes:
    """Gently denoise a page while preserving edges and thin strokes.

    Uses non-local means on the grayscale image. The output stays grayscale
    (8-bit) and is intentionally not binarized.
    """
    _require_cv2()
    image = _decode_png(png_bytes)
    gray = _as_gray(image)
    # Small h keeps faint diacritics; large search window still removes grain.
    cleaned = cv2.fastNlMeansDenoising(
        gray, None, h=3, templateWindowSize=7, searchWindowSize=21
    )
    return _encode_png(cleaned)


def threshold_otsu(png_bytes: bytes) -> bytes:
    """Binarize a page with Otsu's method (opt-in, black text on white).

    This is the only step that discards grayscale information, so it should be
    applied deliberately rather than as part of the default preprocessing
    chain when faint strokes matter.
    """
    _require_cv2()
    image = _decode_png(png_bytes)
    gray = _as_gray(image)
    # Blur before thresholding stabilises Otsu on noisy scans; no morphology is
    # applied so thin strokes are not eroded.
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    _, binary = cv2.threshold(
        blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )
    return _encode_png(binary)


__all__ = [
    "to_grayscale",
    "estimate_skew_angle",
    "deskew",
    "denoise",
    "threshold_otsu",
]
