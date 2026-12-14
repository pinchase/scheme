#!/bin/sh
set -eu

# Compose runs a single API instance. For multi-instance deployments, run migrate
# once as a release job and start the API containers with SKIP_MIGRATIONS=1.
if [ "${SKIP_MIGRATIONS:-0}" != "1" ]; then
  python manage.py migrate --noinput
fi

# Render provides PORT at runtime; Compose uses the local 8000 default.
if [ "${1:-}" = "gunicorn" ]; then
  set -- "$@" --bind "0.0.0.0:${PORT:-8000}"
fi
exec "$@"
