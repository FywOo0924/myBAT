#!/usr/bin/env bash
# One-command local startup for BA Analyzer.
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON:-python3}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
DB="${DB:-data/ba_analyzer.db}"
REPLAY="${REPLAY:-}"
OPEN_BROWSER="${OPEN_BROWSER:-1}"
SKIP_SETUP="${SKIP_SETUP:-0}"
SERVER_PID=""

usage() {
  cat <<'EOF'
Usage: ./start.sh [options]

Options:
  --port PORT       Listen port (default: 8000, or PORT env)
  --host HOST       Listen host (default: 127.0.0.1, or HOST env)
  --db PATH         SQLite path (default: data/ba_analyzer.db)
  --replay PATH     Import the specified replay before starting
  --no-browser      Start the server without opening a browser
  --skip-setup      Skip replay/asset setup and only start the server
  -h, --help        Show this help

Environment equivalents: PYTHON, HOST, PORT, DB, REPLAY, OPEN_BROWSER=0,
SKIP_SETUP=1. The server binds to localhost by default.
EOF
}

log() { printf '[BA Analyzer] %s\n' "$*"; }
die() { printf '[BA Analyzer] ERROR: %s\n' "$*" >&2; exit 1; }

while (($#)); do
  case "$1" in
    --port) [[ $# -ge 2 ]] || die "--port requires a value"; PORT="$2"; shift 2 ;;
    --host) [[ $# -ge 2 ]] || die "--host requires a value"; HOST="$2"; shift 2 ;;
    --db) [[ $# -ge 2 ]] || die "--db requires a value"; DB="$2"; shift 2 ;;
    --replay) [[ $# -ge 2 ]] || die "--replay requires a value"; REPLAY="$2"; shift 2 ;;
    --no-browser) OPEN_BROWSER=0; shift ;;
    --skip-setup) SKIP_SETUP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1 (use --help)" ;;
  esac
done

[[ "$PORT" =~ ^[0-9]+$ ]] && ((PORT >= 1 && PORT <= 65535)) || die "Invalid port: $PORT"
command -v "$PYTHON_BIN" >/dev/null 2>&1 || die "Python 3 is required"
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 10)' || die "Python 3.10+ is required"
mkdir -p data

# Prefer the project-local dependencies, then normal user/system installations.
if [[ -d "$ROOT_DIR/.deps" ]]; then
  export PYTHONPATH="$ROOT_DIR/.deps${PYTHONPATH:+:$PYTHONPATH}"
fi

if ! "$PYTHON_BIN" -c 'import fastapi, uvicorn, numpy, PIL' >/dev/null 2>&1; then
  log "Web dependencies are missing; installing into .deps/ (one-time setup)"
  mkdir -p .deps .cache
  if ! "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
    log "Bootstrapping pip locally; system Python will not be changed"
    "$PYTHON_BIN" - <<'PY'
import urllib.request
request = urllib.request.Request(
    "https://bootstrap.pypa.io/get-pip.py",
    headers={"User-Agent": "ba-analyzer-start"},
)
with urllib.request.urlopen(request, timeout=60) as response:
    payload = response.read()
with open(".cache/get-pip.py", "wb") as output:
    output.write(payload)
PY
    "$PYTHON_BIN" .cache/get-pip.py --target .deps
    export PYTHONPATH="$ROOT_DIR/.deps${PYTHONPATH:+:$PYTHONPATH}"
  fi
  "$PYTHON_BIN" -m pip install --disable-pip-version-check --target .deps fastapi uvicorn numpy Pillow
fi
"$PYTHON_BIN" -c 'import fastapi, uvicorn, numpy, PIL' >/dev/null 2>&1 || die "Could not load FastAPI/Uvicorn"

if [[ "$SKIP_SETUP" != 1 ]]; then
  PREPARE_ARGS=(prepare --db "$DB")
  if [[ -n "$REPLAY" ]]; then
    PREPARE_ARGS+=(--replay "$REPLAY")
  fi
  "$PYTHON_BIN" -m ba_analyzer "${PREPARE_ARGS[@]}"
fi

URL="http://$HOST:$PORT"

open_url() {
  [[ "$OPEN_BROWSER" == 1 ]] || return 0
  if command -v xdg-open >/dev/null 2>&1; then
    nohup xdg-open "$URL" >/dev/null 2>&1 &
  elif command -v open >/dev/null 2>&1; then
    nohup open "$URL" >/dev/null 2>&1 &
  else
    log "Open $URL in your browser"
  fi
}

# Reuse an already-running instance instead of failing on the same port.
if "$PYTHON_BIN" - "$URL" >/dev/null 2>&1 <<'PY'
import json, sys, urllib.request
with urllib.request.urlopen(sys.argv[1] + "/api/health", timeout=1) as response:
    assert json.load(response)["status"] == "ok"
PY
then
  log "Existing server found at $URL"
  open_url
  exit 0
fi

log "Starting $URL (log: data/server.log)"
"$PYTHON_BIN" -m ba_analyzer serve --db "$DB" --host "$HOST" --port "$PORT" >data/server.log 2>&1 &
SERVER_PID=$!
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

READY=0
for _ in $(seq 1 60); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    cat data/server.log >&2
    die "Server exited during startup"
  fi
  if "$PYTHON_BIN" - "$URL" >/dev/null 2>&1 <<'PY'
import json, sys, urllib.request
with urllib.request.urlopen(sys.argv[1] + "/api/health", timeout=1) as response:
    assert json.load(response)["status"] == "ok"
PY
  then
    READY=1
    break
  fi
  sleep 0.5
done
[[ "$READY" == 1 ]] || die "Server did not become ready within 30 seconds; see data/server.log"

log "Ready: $URL — press Ctrl+C to stop"
open_url
wait "$SERVER_PID" || true
