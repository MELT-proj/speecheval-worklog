#!/usr/bin/env bash
# Run the SpeechEval worklog with gunicorn in production mode.
# Defaults match the deployed server: logs from ~/melt-data/eval-runs, cache
# in ~/worklog/worklog.sqlite, port 8765, log in ~/worklog/run.log.
# WORKLOG_CONFIG, WORKLOG_ROOT(S), WORKLOG_CACHE, WORKLOG_HOST, WORKLOG_PORT
# and WORKLOG_PASSWORD override the corresponding values.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Load the deployment's environment file (WORKLOG_PASSWORD, optional overrides).
ENV_FILE="${WORKLOG_ENV_FILE:-$HOME/worklog/worklog.env}"
if [[ -n "${WORKLOG_ENV_FILE:-}" && ! -f "$ENV_FILE" ]]; then
  echo "environment file not found: $ENV_FILE" >&2
  exit 1
fi
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

export WORKLOG_ROOT="${WORKLOG_ROOT:-$HOME/melt-data/eval-runs}"
export WORKLOG_CACHE="${WORKLOG_CACHE:-$HOME/worklog/worklog.sqlite}"
export WORKLOG_PORT="${WORKLOG_PORT:-8765}"
LOG_FILE="${WORKLOG_LOG_FILE-$HOME/worklog/run.log}"
if [[ -n "$LOG_FILE" ]]; then
  mkdir -p "$(dirname "$LOG_FILE")"
  exec > >(tee -a "$LOG_FILE") 2>&1
fi

if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PYTHON="$ROOT/.venv/bin/python"
else
  PYTHON="${PYTHON:-python3}"
fi

if [[ -x "$ROOT/.venv/bin/gunicorn" ]]; then
  GUNICORN="$ROOT/.venv/bin/gunicorn"
elif command -v gunicorn >/dev/null 2>&1; then
  GUNICORN="$(command -v gunicorn)"
else
  echo "gunicorn is not installed; run: $PYTHON -m pip install -r requirements.txt" >&2
  exit 1
fi

BIND="$("$PYTHON" - <<'PY'
from worklog.app import config_from_environment

config = config_from_environment()
host = config.host
if ":" in host and not host.startswith("["):
    host = f"[{host}]"
print(f"{host}:{config.port}")
PY
)"

WORKERS="${WORKLOG_WORKERS:-1}"
THREADS="${WORKLOG_THREADS:-8}"
TIMEOUT="${WORKLOG_TIMEOUT:-120}"

echo "Starting SpeechEval worklog with gunicorn on ${BIND} (workers=${WORKERS}, threads=${THREADS})" >&2

exec "$GUNICORN" \
  --workers "$WORKERS" \
  --worker-class gthread \
  --threads "$THREADS" \
  --timeout "$TIMEOUT" \
  --bind "$BIND" \
  --access-logfile - \
  --error-logfile - \
  "$@" \
  worklog.wsgi:app
