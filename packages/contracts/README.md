# OpenDoc AI — Canonical Document Contracts

This package holds the **language-agnostic contract** for the canonical document
shape produced by every OpenDoc AI engine adapter (native PDF, Docling,
PaddleOCR, ...). The Python Pydantic model lives at
`python/opendoc_ai/schemas/document.py`; the JSON Schema in this directory is
the wire/interop form that non-Python consumers (JS UI, Go workers, external
RAG pipelines) validate against.

## Files

| File | Purpose |
|---|---|
| `canonical.schema.json` | JSON Schema (draft 2020-12) for `CanonicalDocument`. |
| `README.md` | This file — versioning rules and how to regenerate. |

`canonical.schema.json` is the single source of truth for the canonical wire
contract. Any other contract file in this directory (e.g. an OpenAPI document
owned by a different module) must reference — not redefine — this schema.

## Schema identity

- **`$schema`**: `https://json-schema.org/draft/2020-12/schema`
- **`$id`**: `https://opendoc.ai/schemas/canonical/<major>.<minor>`
  (e.g. `https://opendoc.ai/schemas/canonical/1.0` for the current release).
- The `$id` is the **stable URL** consumers should resolve/fetch. The file in
  this repo is the source of truth; the URL is reserved for future hosting.

The `$id` version always matches the `CanonicalDocument.schema_version` string
shipped in every output document (currently `"1.0"`).

## Versioning rules

The schema follows a **SemVer-like** policy tied to
`CanonicalDocument.schema_version` (the string field on every output document,
currently `"1.0"`). The rules come from Master Plan §11.7.

| Change kind | Example | Bump | Backward compatible? |
|---|---|---|---|
| Add an **optional** field with a default | new `render_dpi` on `Page` | minor (`1.0` → `1.1`) | yes — old documents still validate |
| Add a new `ElementType` enum value | `formula` | minor | yes — old documents still validate |
| Add a new `$defs` entry (new sub-model) | `Citation` | minor | yes |
| **Rename** a field | `coordinate_system` → `coordinate_space` | **major** (`1.x` → `2.0`) | **no** — requires migration |
| **Remove** a field | drop `bbox_reference` | **major** | **no** |
| **Change field semantics or type** | `confidence.value` from `float` to `string` | **major** | **no** |
| Tighten a constraint (narrow range, new `required`) | bbox `x1 >= x0` | **major** if it rejects previously-valid docs | case-by-case; treat as major |

**Hard rules:**

1. Every output document carries `schema_version` as a **string** (`"1.0"`),
   never an integer.
2. Minor bumps are **additive only**: new optional fields, new enum members,
   new `$defs`. Old documents MUST continue to validate against the new minor
   schema.
3. Major bumps change the `$id` path segment and the `schema_version` default.
   A migration/conversion tool is required before the old schema is removed.
4. Field semantics are **never** changed in-place. If you need different
   meaning, add a new field and deprecate the old one.
5. Deprecation is announced one minor release ahead: mark the field
   `"deprecated": true` in the schema and document the replacement, then
   remove it only in the next major.

## Regenerating the JSON Schema

The JSON Schema is derived from the Pydantic model at runtime so it cannot
drift. Do **not** hand-edit `canonical.schema.json`. To regenerate:

```bash
cd /home/kronosss2002/Desktop/AI_APPLIED/OpenDocAI
. .venv/bin/activate
export PYTHONPATH=$PWD/python

python - <<'PY'
import json
from opendoc_ai.schemas import CanonicalDocument

schema = CanonicalDocument.model_json_schema()
schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
schema["$id"] = "https://opendoc.ai/schemas/canonical/1.0"
schema["title"] = "CanonicalDocument"
schema["description"] = (
    "OpenDoc AI canonical document contract, schema v1.0. "
    "There is exactly ONE bbox frame: CropBox-relative points, origin top-left, "
    "y pointing down. Every bbox carries coordinate_space + origin. "
    "Adapters must invert render/rotation/deskew transforms before writing a bbox."
)

# Mirror Pydantic validators that JSON Schema cannot infer:
# - BBox: normalized_0_1 coordinates must live in [0, 1]
# - Confidence.value: [0, 1] when present
# - schema_version: non-empty string
defs = schema["$defs"]
defs["BBox"]["if"] = {"properties": {"coordinate_space": {"const": "normalized_0_1"}}}
defs["BBox"]["then"] = {
    "properties": {name: {"minimum": 0.0, "maximum": 1.0}
                   for name in ("x0", "y0", "x1", "y1")}
}
for branch in defs["Confidence"]["properties"]["value"].get("anyOf", []):
    if branch.get("type") == "number":
        branch["minimum"], branch["maximum"] = 0.0, 1.0
schema["properties"]["schema_version"]["minLength"] = 1

# Header keys first so diffs stay readable.
ordered = {k: schema[k] for k in ("$schema", "$id", "title", "description") if k in schema}
for key in ("$defs", "properties", "required", "type"):
    if key in schema:
        ordered[key] = schema[key]

with open("packages/contracts/canonical.schema.json", "w", encoding="utf-8") as fh:
    json.dump(ordered, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
PY
```

Then validate the meta-schema:

```bash
python -c "
import json, jsonschema
s = json.load(open('packages/contracts/canonical.schema.json'))
jsonschema.Draft202012Validator.check_schema(s)
print('meta-schema OK')
"
```

## Contract tests

`tests/test_canonical_schema.py` asserts:

1. The file is a valid JSON Schema draft 2020-12 document (`$schema` is
   draft 2020-12 and the meta-schema check passes).
2. The schema mirrors the Pydantic model: the root `required` set and every
   `$defs` entry match, and the `ElementType` enum equals the Python enum.
3. A real pipeline output (`tests/fixtures/simple.pdf` processed through
   `NativePdfEngine`) validates against it.
4. A hand-built minimal document with a page, element and normalized bbox
   validates.
5. Negative cases: a `normalized_0_1` bbox outside `[0, 1]` and a confidence
   value outside `[0, 1]` are rejected.

Note: the cross-field rule `x1 >= x0` / `y1 >= y0` is enforced by the Pydantic
model but cannot be expressed with plain JSON Schema keywords, so a bbox with
inverted coordinates is caught at the model boundary (Pydantic), not by
generic JSON Schema validators.

Run with:

```bash
cd /home/kronosss2002/Desktop/AI_APPLIED/OpenDocAI
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m pytest tests/test_canonical_schema.py -q
```

If `jsonschema` is not installed in the active environment, the tests skip
with a clear message rather than failing — `jsonschema` is an optional test
dependency, not a runtime dependency of the core package.

## Coordinate frame (one source of truth)

See `docs/decisions/ADR-001-canonical-coordinates.md`. In short:

- **One frame**: CropBox-relative points, origin top-left, y down.
- `Page.width` / `Page.height` are the *rotated* CropBox dimensions — the
  values you multiply a `normalized_0_1` bbox by to get points.
- Every bbox carries `coordinate_space` + `origin`. Do not introduce a
  second field name (`coordinate_system`, etc.).
- Adapters invert render scale, `/Rotate`, deskew and CropBox offset
  **before** writing a bbox. Raw engine boxes, if kept, go in
  `attributes.raw_bbox`.

## Integration hook

- **Producers**: `python/opendoc_ai/pipeline.py` and engine adapters emit
  `CanonicalDocument.model_dump_json()`, which is guaranteed to validate
  against this schema for the matching `schema_version`.
- **Consumers**: the API (`/api/v1/runs/{run_id}/result`) and any external
  tool consume the `canonical_document` artifact; validate it against
  `canonical.schema.json` before trusting element/bbox fields.
- **CI**: run `pytest tests/test_canonical_schema.py` whenever
  `python/opendoc_ai/schemas/document.py` changes to catch drift.
