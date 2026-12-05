# Reference datasets

Small reference subsets of public receipt benchmarks, used only for evaluation
smoke tests. Nothing here is training data. License and provenance rows live in
[`THIRD_PARTY_DATASETS.md`](../../THIRD_PARTY_DATASETS.md) (plan §16.2).

## Availability

| Subset | Status | Source | License |
|---|---|---|---|
| `cord/` | **Available** — 20 test images + `gt_parse` JSON (downloaded 2026-12-05) | [`naver-clova-ix/cord-v1`](https://huggingface.co/datasets/naver-clova-ix/cord-v1), HuggingFace datasets-server rows API | CC-BY-4.0 |
| `sroie/` | **Available** — 20 train images + OCR JSON (downloaded 2026-12-05) | [`arvindrajan92/sroie_document_understanding`](https://huggingface.co/datasets/arvindrajan92/sroie_document_understanding), HuggingFace datasets-server rows API | MIT (mirror; original SROIE 2019 is academic-research release) |

## Why a subset

The full archives are large (CORD test split ≈ 234 MB parquet; SROIE full
train ≈ 217 MB, SROIE text-recognition train zip ≈ 116 MB) and the original
SROIE host (`prhlt.icom.upv.es`) does not resolve from this network. Only the
first 20 rows of one split per dataset were pulled, which is enough for
reference-format checks and evaluation smoke tests.

## Notes on the mirrors

- **CORD**: the official `naver-clova-ix/cord-v1` dataset card states
  `license: cc-by-4.0`. Rows were fetched via
  `datasets-server.huggingface.co/rows` so only 20 images + JSON were
  retrieved instead of the full parquet shards.
- **SROIE**: the official SROIE 2019 dataset (ICDAR 2019) was historically
  distributed only for academic research and its original host is unreachable.
  The `arvindrajan92/sroie_document_understanding` mirror re-labels SROIE with
  per-line OCR boxes/labels and is marked MIT on its dataset card; each sample
  carries the `ocr` array (`{box, label, text}`).

## Format

Each sample is a pair of `<name>.jpg` + `<name>.json`:

- CORD: `cord_test_NNN.json` holds the parsed `gt_parse` object
  (`menu`, `total`, `vat`, …).
- SROIE: `sroie_train_NNN.json` holds `{"file_name": ..., "ocr": [...]}`
  with 4-point `box`, `label`, and `text` per line.

Tests that consume these files must `pytest.skip` when the directories are
empty or absent (see `tests/test_reference_datasets.py`).

## Unavailable datasets (this environment)

| Dataset | Attempted | Result |
|---|---|---|
| SROIE (official host) | `https://prhlt.icom.upv.es/sroie-v2/` | `curl: (6) Could not resolve host: prhlt.icom.upv.es` |
| SROIE (`nnhuyhoang/SROIE` HF mirror) | HuggingFace `resolve/main/data.zip` | HTTP 200 with body `Invalid username or password.` (gated/private repo) |
| Full CORD parquet shards | `naver-clova-ix/cord-v1` train shards (≈ 4 × 234 MB) | Not attempted — exceeded the small-subset budget; only 20 test rows fetched via rows API instead |
