#!/usr/bin/env bash
# Generate an SBOM for OpenDoc AI.
#
# Outputs (into ${SBOM_OUT}, default ./sbom):
#   - sbom/syft.cdx.json        CycloneDX SBOM from syft (repo directory scan)
#   - sbom/sbom.syft.json       Syft native JSON inventory
#   - sbom/python-licenses.csv  Python dependency licenses via pip-licenses
#
# Tools:
#   - pip-licenses: required (pip install pip-licenses)
#   - syft: optional; skipped with a warning when not installed
set -euo pipefail

SBOM_OUT="${SBOM_OUT:-sbom}"
mkdir -p "${SBOM_OUT}"

echo "[sbom] output directory: ${SBOM_OUT}"

if command -v pip-licenses >/dev/null 2>&1; then
  echo "[sbom] generating Python license inventory (pip-licenses)"
  pip-licenses \
    --format=csv \
    --with-urls \
    --with-license-file \
    --output-file="${SBOM_OUT}/python-licenses.csv"
else
  echo "[sbom] ERROR: pip-licenses not found. Install with: pip install pip-licenses" >&2
  exit 1
fi

if command -v syft >/dev/null 2>&1; then
  echo "[sbom] generating SBOM with syft ($(syft version 2>/dev/null | head -n1))"
  syft dir:. \
    --exclude ./node_modules \
    --exclude ./apps/web/node_modules \
    --exclude ./.venv \
    --exclude ./.git \
    --exclude ./data \
    --exclude ./datasets \
    --output cyclonedx-json="${SBOM_OUT}/syft.cdx.json" \
    --output syft-json="${SBOM_OUT}/sbom.syft.json"
else
  echo "[sbom] WARNING: syft not installed — skipping syft SBOM (https://github.com/anchore/syft)" >&2
fi

echo "[sbom] done:"
ls -la "${SBOM_OUT}"
