# Reference Datasets for Benchmarking

This directory contains public datasets used to evaluate OpenDoc AI's OCR, layout analysis, and KIE capabilities.

## Available Datasets

### FUNSD (Form Understanding in Noisy Scanned Documents)
- **Source:** https://guillaumejaume.github.io/FUNSD/
- **License:** CC BY 4.0
- **Size:** 199 annotated forms
- **Purpose:** Key Information Extraction (KIE) benchmark
- **Downloaded:** 2026-12-05

### SROIE (Scanned Receipts OCR and Information Extraction)
- **Source:** https://github.com/huangshanzhr/SROIE2019
- **License:** Research only
- **Size:** 1,000 receipts
- **Purpose:** Receipt OCR + field extraction
- **Status:** Pending (Google Drive link requires manual download)

### CORD (Consolidated Receipt Dataset)
- **Source:** https://github.com/clovaai/cord
- **License:** CC BY-NC 4.0 (non-commercial)
- **Size:** 800 receipts (80 train, 100 val, 100 test)
- **Purpose:** Receipt parsing benchmark
- **Status:** Pending

## Planned Datasets (Not Yet Downloaded)

### PubLayNet
- **Source:** https://github.com/ibm-aur-nlp/PubLayNet
- **Size:** ~360K document layout images (~10 GB)
- **Purpose:** Layout analysis benchmark
- **Reason not downloaded:** Too large for automated download (10GB+)

### PubTables-1M
- **Source:** https://github.com/ibm-aur-nlp/PubTables-1M
- **Size:** ~1 million table images (~50-100 GB)
- **Purpose:** Table structure recognition benchmark
- **Reason not downloaded:** Too large (50GB+)

### DocVQA
- **Source:** https://www.docvqa.org/
- **Size:** ~50K document images + QA pairs
- **Purpose:** Document visual question answering
- **Reason not downloaded:** Requires HuggingFace authentication

### OmniDocBench
- **Source:** https://github.com/opendatalab/OmniDocBench
- **Size:** ~1 GB
- **Purpose:** Diverse document parsing benchmark
- **Reason not downloaded:** Timeout during automated download

## Usage

These datasets are used in:
- `benchmarks/runner.py` - automated benchmark execution
- `benchmarks/reports/` - dated benchmark results
- `tests/test_benchmark_*.py` - integration tests

## License Compliance

Each dataset subdirectory contains a `LICENSE-note.md` file documenting:
- Source URL
- License terms
- Citation information
- Usage restrictions

**Important:** Always check license before using datasets in commercial products.
