# Field-level KIE benchmark — 2026-12-06

- Generated: `2026-12-06T03:28:08.648924+00:00`
- Mode: `kie` (offline baseline, no network/LLM)
- Datasets: CORD + SROIE reference subsets under `datasets/reference/`

## Summary

| dataset | n | precision | recall | f1 | exact match |
|---|---:|---:|---:|---:|---:|
| cord | 20 | 0.620 | 0.690 | 0.653 | 0.250 |
| sroie | 20 | 0.753 | 0.725 | 0.739 | 0.250 |
| **overall** | 40 | **0.686** | **0.709** | **0.697** | **0.250** |

## Per-field F1 (overall micro)

| field | precision | recall | f1 | tp | fp | fn |
|---|---:|---:|---:|---:|---:|---:|
| address | 0.444 | 0.600 | 0.511 | 12 | 15 | 8 |
| cash | 1.000 | 0.733 | 0.846 | 11 | 0 | 4 |
| change | 1.000 | 0.667 | 0.800 | 8 | 0 | 4 |
| company | 0.475 | 0.950 | 0.633 | 19 | 21 | 1 |
| date | 0.950 | 0.950 | 0.950 | 19 | 1 | 1 |
| discount | 0.000 | 0.000 | 0.000 | 0 | 0 | 3 |
| subtotal | 0.917 | 0.786 | 0.846 | 11 | 1 | 3 |
| tax | 1.000 | 0.375 | 0.545 | 3 | 0 | 5 |
| total | 0.686 | 0.615 | 0.649 | 24 | 11 | 15 |

## Method

- **Gold:** CORD `gt_parse` flattened to canonical fields (`total`, `cash`, `change`, `subtotal`, `tax`, `discount`); SROIE entity labels `company` / `address` / `date` / `total` (multi-box values joined with a space).
- **Pred:** naive offline baseline over reconstructed plain text (CORD `valid_line` words in reading order; SROIE OCR boxes in annotation order), via `opendoc_ai.extraction.kie` when importable plus a pure-stdlib regex fallback.
- **Score:** micro precision/recall/F1 over field occurrences; a wrong value counts as both FP and FN; exact string match after normalization (currency prefixes stripped, whitespace collapsed, date tokens compared).

Report JSON: `field-eval-2026-12-06.json`
