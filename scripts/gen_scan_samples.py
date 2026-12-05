"""Degrade the ten synthetic PDFs into scan-like PNG samples.

Each PDF in ``datasets/samples/`` is rendered at 150 dpi and pushed through a
deterministic degradation pipeline (fixed seed, no wall-clock or OS entropy):

1. additive zero-mean Gaussian noise (shared luminance plane, sigma 12),
2. rotation drawn uniformly from -4° to +4° (white fill, canvas expanded),
3. JPEG round-trip at quality 60,
4. a semi-transparent red stamp rectangle overlaid on three samples.

Output: ``datasets/scan_samples/*.png`` plus ``manifest_scan.json``.

The manifest follows ``datasets/manifests/schema.json``: every id is the source
id prefixed with ``scan-``, ``ground_truth_text`` / ``ground_truth_fields`` are
copied verbatim, so the set stays usable by
:func:`opendoc_ai.eval.runner.load_manifest`.  Per-sample degradation metadata
(rotation angle, stamp flag) lives in the top-level ``degradation`` block
(the schema allows additional top-level properties).

Usage::

    python scripts/gen_scan_samples.py
    python scripts/gen_scan_samples.py --out-dir /tmp/scan --source-dir datasets/samples

PyMuPDF renders the PDFs and Pillow performs every image operation; both are
import-guarded the same way as the other generators in this repository.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import sys
from pathlib import Path
from typing import Any

try:  # PyMuPDF is a core dependency but keep the module import-safe.
    import pymupdf
except ImportError:  # pragma: no cover - exercised only without pymupdf
    pymupdf = None  # type: ignore[assignment]

try:  # Pillow lives in the optional ``ocr`` extra.
    from PIL import Image, ImageChops, ImageDraw
except ImportError:  # pragma: no cover - exercised only without Pillow
    Image = None  # type: ignore[assignment,misc]
    ImageChops = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]

GENERATOR = "scripts/gen_scan_samples.py"
SCHEMA_VERSION = "1.0"
ID_PREFIX = "scan-"

# Degradation parameters — all fixed so re-runs are byte-identical.
SEED = 20261205
RENDER_DPI = 150
NOISE_SIGMA = 12.0
JPEG_QUALITY = 60
ROTATION_MIN_DEG = -4.0
ROTATION_MAX_DEG = 4.0
# Zero-based indices into the source manifest order (invoice_001..receipt_001)
# that receive the stamp rectangle overlay: invoice_003, report_001, receipt_001.
STAMP_INDICES: tuple[int, ...] = (2, 5, 9)
TOTAL_SIZE_LIMIT_BYTES = 25 * 1024 * 1024

SAMPLE_CATEGORY = "scanned_pdf"


# ---------------------------------------------------------------------------
# Dependency guards
# ---------------------------------------------------------------------------


def _require_pymupdf() -> Any:
    if pymupdf is None:  # pragma: no cover - exercised only without pymupdf
        raise RuntimeError("PyMuPDF is required to render samples: pip install pymupdf")
    return pymupdf


def _require_pil() -> Any:
    if Image is None:  # pragma: no cover - exercised only without Pillow
        raise RuntimeError("Pillow is required to degrade samples: pip install Pillow")
    return Image


# ---------------------------------------------------------------------------
# Degradation steps (PIL only, deterministic)
# ---------------------------------------------------------------------------


def render_pdf_page(path: Path) -> Any:
    """Render page 0 of ``path`` at ``RENDER_DPI`` as an RGB Pillow image."""

    pdf = _require_pymupdf()
    document = pdf.open(str(path))
    try:
        if document.page_count < 1:
            raise RuntimeError(f"{path} has no pages to render")
        pixmap = document[0].get_pixmap(dpi=RENDER_DPI, alpha=False)
    finally:
        document.close()
    if pixmap.n != 3:
        pixmap = pdf.Pixmap(pdf.csRGB, pixmap)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def add_gaussian_noise(image: Any, sigma: float, rng: random.Random) -> Any:
    """Return ``image`` plus additive zero-mean Gaussian noise.

    A single luminance noise plane is shared by the three RGB channels
    (monochrome sensor noise).  The plane is generated around 128 and
    re-centred by ``offset=-128`` inside the saturating add, so the result is
    clipped to ``[0, 255]`` like any real sensor readout.
    """

    _require_pil()
    width, height = image.size
    count = width * height
    gauss = rng.gauss
    buffer = bytearray(count)
    for i in range(count):
        value = 128.0 + gauss(0.0, sigma)
        if value <= 0.0:
            buffer[i] = 0
        elif value >= 255.0:
            buffer[i] = 255
        else:
            buffer[i] = int(value)
    plane = Image.frombytes("L", (width, height), bytes(buffer))
    noise = Image.merge("RGB", (plane, plane, plane))
    return ImageChops.add(image.convert("RGB"), noise, scale=1.0, offset=-128)


def rotate_image(image: Any, angle_deg: float) -> Any:
    """Rotate by ``angle_deg`` keeping the whole page (white fill, expanded)."""

    return image.rotate(
        angle_deg,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=(255, 255, 255),
    )


def jpeg_reencode(image: Any, quality: int) -> Any:
    """Round-trip through JPEG at ``quality`` to mimic a lossy scan pipeline."""

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    buffer.seek(0)
    with Image.open(buffer) as reloaded:
        return reloaded.convert(image.mode)


def stamp_rectangle(image: Any) -> Any:
    """Overlay a semi-transparent red rectangle (rubber-stamp mark) top-right."""

    base = image.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = base.size
    box = (
        int(width * 0.55),
        int(height * 0.05),
        int(width * 0.95),
        int(height * 0.18),
    )
    thickness = max(4, min(width, height) // 150)
    draw.rectangle(box, outline=(190, 30, 40, 175), width=thickness)
    return Image.alpha_composite(base, overlay).convert("RGB")


def degrade_image(image: Any, *, index: int) -> tuple[Any, dict[str, Any]]:
    """Run the full degradation pipeline on one rendered page.

    ``index`` is the zero-based position of the sample in the source manifest;
    it seeds the noise and rotation streams so every sample degrades
    differently but reproducibly.  Returns the image plus a small metadata
    dict (``rotation_deg``, ``stamped``).
    """

    _require_pil()
    noise_rng = random.Random(f"{SEED}:noise:{index}")
    rotation_rng = random.Random(f"{SEED}:rotation:{index}")

    degraded = add_gaussian_noise(image, NOISE_SIGMA, noise_rng)
    angle = rotation_rng.uniform(ROTATION_MIN_DEG, ROTATION_MAX_DEG)
    degraded = rotate_image(degraded, angle)
    degraded = jpeg_reencode(degraded, JPEG_QUALITY)

    stamped = index in STAMP_INDICES
    if stamped:
        degraded = stamp_rectangle(degraded)

    return degraded, {"rotation_deg": round(angle, 3), "stamped": stamped}


# ---------------------------------------------------------------------------
# Manifest + orchestration
# ---------------------------------------------------------------------------


def source_to_manifest_entry(source: dict[str, Any], png_name: str) -> dict[str, Any]:
    """Convert a source-manifest entry into a schema-valid scan entry.

    ``id`` gains the ``scan-`` prefix; ``ground_truth_text`` (and the optional
    ``ground_truth_fields``) are copied verbatim.
    """

    entry: dict[str, Any] = {
        "id": f"{ID_PREFIX}{source['id']}",
        "path": png_name,
        "split": source["split"],
        "license": source.get("license", "synthetic"),
        "source": GENERATOR,
        "document_type": source["document_type"],
        "category": SAMPLE_CATEGORY,
        "language": source["language"],
        "ground_truth_text": source["ground_truth_text"],
    }
    if "ground_truth_fields" in source:
        entry["ground_truth_fields"] = source["ground_truth_fields"]
    return entry


def generate(
    out_dir: Path | str,
    source_dir: Path | str | None = None,
    manifest_path: Path | str | None = None,
) -> Path:
    """Degrade every source PDF into a PNG and write ``manifest_scan.json``.

    Files are produced deterministically: re-running overwrites them with
    byte-identical content.  Returns the manifest path.
    """

    _require_pil()
    _require_pymupdf()

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    source = (
        Path(source_dir)
        if source_dir is not None
        else Path(__file__).resolve().parents[1] / "datasets" / "samples"
    )

    source_manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    source_entries: list[dict[str, Any]] = source_manifest["samples"]

    entries: list[dict[str, Any]] = []
    rotations: dict[str, float] = {}
    stamped_ids: list[str] = []

    for index, src in enumerate(source_entries):
        rendered = render_pdf_page(source / str(src["path"]))
        degraded, meta = degrade_image(rendered, index=index)

        png_name = Path(str(src["path"])).stem + ".png"
        degraded.save(out / png_name, format="PNG")

        entry = source_to_manifest_entry(src, png_name)
        entries.append(entry)
        rotations[entry["id"]] = meta["rotation_deg"]
        if meta["stamped"]:
            stamped_ids.append(entry["id"])

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "name": "opendoc-scan-samples",
        "description": (
            "Ten degraded scan renditions of the synthetic PDFs in "
            "datasets/samples: rendered at 150 dpi, additive Gaussian noise "
            f"(sigma {NOISE_SIGMA:g}), rotation drawn from "
            f"{ROTATION_MIN_DEG:g} to {ROTATION_MAX_DEG:g} degrees, JPEG "
            f"quality-{JPEG_QUALITY} round-trip, and a red stamp rectangle on "
            "three samples. ids carry the 'scan-' prefix; ground truth is "
            "copied from the source manifest. Fully synthetic, no real "
            "personal data."
        ),
        "generator": GENERATOR,
        "degradation": {
            "seed": SEED,
            "render_dpi": RENDER_DPI,
            "noise": "gaussian",
            "noise_sigma": NOISE_SIGMA,
            "noise_channels": "shared_luminance_plane",
            "rotation_deg_range": [ROTATION_MIN_DEG, ROTATION_MAX_DEG],
            "jpeg_quality": JPEG_QUALITY,
            "rotation_deg": rotations,
            "stamped_sample_ids": stamped_ids,
        },
        "samples": entries,
    }

    target = Path(manifest_path) if manifest_path is not None else out / "manifest_scan.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=repo_root / "datasets" / "scan_samples",
        help="Directory for degraded PNGs (default: datasets/scan_samples).",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=repo_root / "datasets" / "samples",
        help="Directory holding the source PDFs and manifest.json.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Manifest path (default: <out-dir>/manifest_scan.json).",
    )
    args = parser.parse_args(argv)

    try:
        manifest_path = generate(args.out_dir, args.source_dir, args.manifest)
    except RuntimeError as exc:  # missing PyMuPDF / Pillow
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = Path(args.out_dir)
    pngs = sorted(out.glob("*.png"))
    total = sum(p.stat().st_size for p in pngs) + manifest_path.stat().st_size
    print(f"generated {len(pngs)} PNGs in {out.resolve()}")
    print(f"manifest: {manifest_path.resolve()}")
    print(f"total: {total / (1024 * 1024):.1f} MB (limit {TOTAL_SIZE_LIMIT_BYTES // (1024 * 1024)} MB)")
    if total >= TOTAL_SIZE_LIMIT_BYTES:
        print("warning: dataset exceeds the 25 MB budget", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
