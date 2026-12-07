#!/bin/sh
# OpenDoc AI container entrypoint.
#
# The API image is started either by compose (`uvicorn ...`) or bare
# `docker run`. TLS certificates are configured via OPENDOC_TLS_CERTFILE /
# OPENDOC_TLS_KEYFILE, but a plain `uvicorn app:app` command never reads them —
# so when BOTH are set and the command is uvicorn, append
# --ssl-certfile/--ssl-keyfile before exec.
#
# Any other command (worker: `python -m opendoc_ai.workers.worker`, etc.) is
# exec'd unchanged. Partial TLS config (only cert or only key) is ignored so
# the container still starts in plain-HTTP mode rather than crashing.
set -eu

cert="${OPENDOC_TLS_CERTFILE:-}"
key="${OPENDOC_TLS_KEYFILE:-}"

if [ -n "$cert" ] && [ -n "$key" ] && [ "$#" -gt 0 ] && [ "$1" = "uvicorn" ]; then
    set -- "$@" --ssl-certfile "$cert" --ssl-keyfile "$key"
fi

exec "$@"
