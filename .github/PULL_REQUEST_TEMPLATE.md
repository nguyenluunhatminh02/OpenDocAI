<!--
Thanks for contributing! Keep PRs to one logical change. See CONTRIBUTING.md
and docs/guides/contributing.md. Never include secrets or .env files.
-->

## What changed

A concise description of the change and the problem it addresses.

## Why

Motivation, linked issue(s), and any relevant design notes or ADRs.

Fixes #

## Type of change

- [ ] Bug fix (non-breaking)
- [ ] New feature (non-breaking)
- [ ] Breaking change (schema, API, or config)
- [ ] Refactor / internal cleanup
- [ ] Docs / tooling / CI

## How to verify

Steps or commands a reviewer can run, e.g.:

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m pytest -q
```

## Checklist

- [ ] Full test suite passes (`make test` / `python -m pytest -q`).
- [ ] Existing tests were not deleted or weakened.
- [ ] New behaviour has tests; bug fixes include a regression test.
- [ ] Optional heavy deps are import-guarded and tests skip cleanly without them.
- [ ] Docs updated if a public endpoint, schema field, or config var changed
      (`README.md`, `docs/guides/api.md`, `packages/contracts/openapi.yaml`).
- [ ] No secrets, credentials, `.env` files, or confidential documents included.
- [ ] Commit messages follow Conventional Commits.

## Screenshots / notes (optional)
