# Security Policy

OpenDoc AI parses untrusted files (PDF, PNG, JPEG) with third-party parsers and
serves results over an HTTP API. We take parser and API security seriously.

## Supported versions

OpenDoc AI is in active `0.1.x` development. Security fixes are applied to the
latest development line; there is no separate long-term support branch yet.

| Version | Supported |
|---|---|
| 0.1.x (latest) | Yes |

## Reporting a vulnerability

**Please do not open a public issue, pull request, or discussion for a security
problem.** Report it privately through one of these channels, in order of
preference:

1. **GitHub private vulnerability reporting** — open a *Security advisory*
   from the repository's **Security** tab
   (`/security/advisories/new`) if the repository has it enabled.
2. **Email the maintainers** — if the repository's *Security* tab is not
   available, use the contact address listed in the repository *About* section
   or in [`README.md`](README.md). If neither exists, request a private channel
   by opening a minimal public issue that contains **no vulnerability details**
   (e.g. "Please enable private vulnerability reporting or provide a security
   contact"), and move the discussion to a private channel once one is set up.

Include:

- A description of the issue and its impact.
- Steps to reproduce, or a minimal proof of concept.
- Affected version / commit and configuration.
- Any suggested fix or mitigation.

We aim to acknowledge reports within a few business days, keep you informed as
we investigate, and credit you in the fix notes unless you ask otherwise. Please
give us a reasonable window to release a fix before any public disclosure.

## Parser attack surface

The document parsers are the most exposed part of the system. Treat every
uploaded file as hostile input:

- **Arbitrary/hostile files.** PDFs and images may be malformed, deeply nested,
  huge, or crafted to crash or exhaust a parser (zip bombs, decompression
  bombs, pathological page trees, embedded scripts). Input is validated for
  magic bytes, size, and page count, but validation is not a full sanitizer.
- **Sandboxing.** Parsing is intended to run under resource limits
  (`security/sandbox.py`: wall-clock timeout, memory caps) in an isolated,
  least-privilege process. In deployments that enable it, keep the sandbox on
  and avoid running parsers in the API process.
- **No execution.** Document content is data. Do not treat extracted text,
  fields, HTML, or table data as trusted markup or code; escape it on output.
- **AGPL note.** PyMuPDF is AGPL-3.0; see
  [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). This is a licensing, not a
  security, concern.

## Deployment hardening

- Set `OPENDOC_API_KEY` and enable `opendoc_ai.api.auth` so requests require
  `X-API-Key`. Never trust a client-supplied workspace/tenant header on its own.
- Do not expose the database or object store publicly; scope credentials and
  use TLS when deployed beyond localhost.
- Never commit `.env` files or real credentials. `.env.example` contains only
  placeholders.
- Keep dependencies patched, and re-audit [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)
  when upgrading engines or model assets.

See `OpenDoc_AI_Master_Plan.md` §17 for the full security design.
