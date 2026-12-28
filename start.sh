#!/bin/bash
set -e
# The environment's own programs: each `poetry run` spends ~0.8s finding them.
bin=/opt/venv/bin
[ -x "$bin/uvicorn" ] || bin="$(poetry env info --path)/bin"
"$bin/alembic" upgrade head
# Settings read env case-insensitively, so accept either spelling.
if [ -n "${SCORECARD_DB_URL:-${scorecard_db_url:-}}" ]; then
  "$bin/alembic" -n scorecard upgrade head
fi
# exec: uvicorn must be the process that gets SIGTERM
exec "$bin/uvicorn" app.api:app --host 0.0.0.0 --port 8000
