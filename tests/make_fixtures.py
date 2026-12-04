"""Generate deterministic test fixtures with PyMuPDF (run once, committed)."""
from pathlib import Path
import pymupdf

out = Path(__file__).parent / "fixtures"
out.mkdir(parents=True, exist_ok=True)

# 1) Simple single-page PDF with two lines.
doc = pymupdf.open()
p = doc.new_page(width=300, height=400)
p.insert_text((40, 60), "Hello OpenDoc", fontsize=16)
p.insert_text((40, 100), "Second paragraph line.", fontsize=11)
doc.save(out / "simple.pdf")

# 2) Rotated page: bbox must be inverted to the rotated frame.
doc = pymupdf.open()
p = doc.new_page(width=200, height=100)
p.insert_text((10, 20), "MARKER", fontsize=10)
p.set_rotation(90)
doc.save(out / "rotated90.pdf")

# 3) Blank page -> EMPTY_PAGE warning.
doc = pymupdf.open()
doc.new_page(width=200, height=200)
doc.save(out / "blank.pdf")

print("fixtures written:", sorted(p.name for p in out.iterdir()))
