#!/bin/sh
set -eu

# Compose runs a single API instance. For multi-instance deployments, run migrate
# once as a release job and start the API containers with SKIP_MIGRATIONS=1.
if [ "${SKIP_MIGRATIONS:-0}" != "1" ]; then
  python manage.py migrate --noinput
fi
exec "$@"
