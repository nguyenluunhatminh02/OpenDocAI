---
name: Bug report
about: Report a defect or unexpected behaviour
title: "bug: "
labels: ["bug"]
assignees: []
---

<!--
Thanks for reporting a bug. Do NOT include secrets, credentials, or private
documents. For security vulnerabilities, STOP and follow SECURITY.md instead
of opening a public issue.
-->

## Summary

A clear, one-sentence description of the bug.

## Steps to reproduce

1.
2.
3.

## Expected behaviour

What you expected to happen.

## Actual behaviour

What actually happened. Include the warning/error code from the response
(e.g. `INVALID_FILE`, `PARSER_TIMEOUT`) and the `request_id` if present.

## Environment

- OpenDoc AI version / commit:
- Python version:
- OS:
- How you ran it: [ ] API  [ ] Worker  [ ] CLI  [ ] Web UI  [ ] Docker Compose
- OCR engine installed (if relevant): [ ] None  [ ] Tesseract  [ ] PaddleOCR  [ ] Docling

## Input document (if relevant)

Describe the file type / how it was produced. **Do not attach confidential
documents.** A minimal, redacted, or synthetic reproducer is ideal.

## Logs / traceback

```
paste relevant logs or traceback here
```

## Additional context

Anything else that might help.
