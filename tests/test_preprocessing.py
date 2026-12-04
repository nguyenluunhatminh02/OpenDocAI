"""Tests for opendoc_ai.preprocessing.image (image preprocessing helpers).

Synthetic pages are built with Pillow; the functions under test use OpenCV +
numpy. Both optional deps are guarded so this file skips cleanly rather than
erroring in environments where they are absent.
"""

from __future__ import annotations

import io

import pytest

cv2 = pytest.importorskip("cv2", reason="OpenCV (cv2) is required for preprocessing tests")
Image = pytest.importorskip("PIL.Image", reason="Pillow is required to build synthetic pages")
ImageDraw = pytest.importorskip("PIL.ImageDraw")

from opendoc_ai.preprocessing.image import (  # noqa: E402  (after importorskip)
    _decode_png,
    denoise,
    deskew,
    estimate_skew_angle,
    threshold_otsu,
    to_grayscale,
)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _text_page(*, bars: int = 10, size: tuple[int, int] = (800, 600)) -> Image.Image:
    """Draw a page of horizontal dark bars that mimic text rows."""
    width, height = size
    image = Image.new("L", size, color=255)
    draw = ImageDraw.Draw(image)
    for index in range(bars):
        y = 60 + index * 50
        draw.rectangle([80, y, width - 80, y + 12], fill=0)
    return image


def _png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _rotated_page(angle_deg: float) -> bytes:
    rotated = _text_page().rotate(
        angle_deg, expand=True, fillcolor=255, resample=Image.BICUBIC
    )
    return _png_bytes(rotated)


def test_to_grayscale_returns_single_channel_png():
    rgb = _text_page().convert("RGB")
    result = to_grayscale(_png_bytes(rgb))

    assert result.startswith(PNG_SIGNATURE)
    decoded = _decode_png(result)
    assert decoded.ndim == 2  # grayscale, not 3-channel
    assert decoded.shape == (600, 800)


@pytest.mark.parametrize("injected", [5.0, -7.0, 3.0])
def test_estimate_skew_angle_recovers_injected_rotation(injected: float):
    estimate = estimate_skew_angle(_rotated_page(injected), max_angle=15.0)
    # The estimator reports the correction angle, i.e. the negative of the
    # injected rotation, within ~1 degree for clean synthetic text.
    assert abs(abs(estimate) - abs(injected)) < 1.0, estimate
    assert abs(estimate) <= 15.0


def test_deskew_returns_png_and_levels_the_page():
    skewed = _rotated_page(6.0)
    before = estimate_skew_angle(skewed, max_angle=15.0)

    straightened, applied = deskew(skewed, max_angle=15.0)

    assert straightened.startswith(PNG_SIGNATURE)
    decoded = _decode_png(straightened)
    assert decoded.ndim == 2
    assert abs(applied - before) < 1e-6

    residual = estimate_skew_angle(straightened, max_angle=15.0)
    assert abs(residual) < 1.0, f"residual skew {residual} after deskew"


def test_deskew_straight_image_keeps_zero_angle():
    result, angle = deskew(_png_bytes(_text_page()))
    assert angle == 0.0
    assert result.startswith(PNG_SIGNATURE)


def test_denoise_preserves_grayscale_without_binarizing():
    noisy = _text_page().convert("L")
    pixels = noisy.load()
    for x in range(0, noisy.width, 3):  # add mild salt noise
        pixels[x, 10] = 180

    result = denoise(_png_bytes(noisy))
    decoded = _decode_png(result)

    assert result.startswith(PNG_SIGNATURE)
    assert decoded.ndim == 2
    # Denoise must NOT hard-binarize: more than two gray levels remain.
    assert len(set(decoded.flatten().tolist())) > 2


def test_threshold_otsu_is_binary():
    result = threshold_otsu(_png_bytes(_text_page()))
    decoded = _decode_png(result)

    assert result.startswith(PNG_SIGNATURE)
    assert set(decoded.flatten().tolist()) <= {0, 255}


def test_blank_page_has_no_skew():
    blank = Image.new("L", (400, 300), color=255)
    assert estimate_skew_angle(_png_bytes(blank)) == 0.0


def test_invalid_payload_raises_value_error():
    with pytest.raises(ValueError):
        to_grayscale(b"definitely-not-an-image")
