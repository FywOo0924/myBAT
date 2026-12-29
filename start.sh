#!/usr/bin/env bash
# One-command local startup for BA Analyzer.
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON:-python3}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
DB="${DB:-data/ba_analyzer.db}"
REPLAY="${REPLAY:-samples/fight_10348003.replay.zip}"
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
  --replay PATH     Replay used when the database is empty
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

if ! "$PYTHON_BIN" -c 'import fastapi, uvicorn' >/dev/null 2>&1; then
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
  "$PYTHON_BIN" -m pip install --disable-pip-version-check --target .deps fastapi uvicorn
fi
"$PYTHON_BIN" -c 'import fastapi, uvicorn' >/dev/null 2>&1 || die "Could not load FastAPI/Uvicorn"

read -r MATCH_COUNT POSITION_COUNT ANALYSIS_COUNT < <("$PYTHON_BIN" - "$DB" <<'PY'
import sqlite3
import sys
from pathlib import Path
path = Path(sys.argv[1])
if not path.is_file():
    print(0, 0, 0)
else:
    try:
        con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        matches = con.execute("SELECT COUNT(*) FROM matches").fetchone()[0] if "matches" in tables else 0
        positions = con.execute("SELECT COUNT(*) FROM semantic_positions").fetchone()[0] if "semantic_positions" in tables else 0
        analysis = con.execute("SELECT COUNT(*) FROM analysis_runs").fetchone()[0] if "analysis_runs" in tables else 0
        print(matches, positions, analysis)
    except sqlite3.Error:
        print(0, 0, 0)
PY
)

if [[ "$SKIP_SETUP" != 1 && "$MATCH_COUNT" != 0 && "$ANALYSIS_COUNT" == 0 ]]; then
  DB_REPLAY="$("$PYTHON_BIN" - "$DB" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
row = con.execute("SELECT replay_path FROM matches ORDER BY fight_id LIMIT 1").fetchone()
print(row[0] if row else "")
PY
)"
  if [[ -n "$DB_REPLAY" && -f "$DB_REPLAY" ]]; then
    REPLAY="$DB_REPLAY"
  fi
fi

if [[ "$SKIP_SETUP" != 1 && ( "$MATCH_COUNT" == 0 || "$POSITION_COUNT" == 0 || "$ANALYSIS_COUNT" == 0 ) ]]; then
  if [[ ! -f "$REPLAY" && "$REPLAY" == "samples/fight_10348003.replay.zip" ]]; then
    log "Downloading the public sample replay"
    "$PYTHON_BIN" -m ba_analyzer download 10348003 --output-dir samples
  fi
  [[ -f "$REPLAY" ]] || die "No imported semantic data and replay not found: $REPLAY"
  SCENE="$("$PYTHON_BIN" - "$REPLAY" <<'PY'
import json, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    manifest = json.loads(archive.read("manifest.json"))
    metadata = json.loads(archive.read(manifest.get("metadataPath", "metadata.json")))
print(metadata["mapSceneName"])
PY
)"
  log "Caching $SCENE map assets and static unit tables"
  "$PYTHON_BIN" -m ba_analyzer assets "$SCENE" --heights >/dev/null
  log "Importing replay and semantic timelines (usually takes 15–30 seconds)"
  "$PYTHON_BIN" -m ba_analyzer import "$REPLAY" --db "$DB" --tactics
fi

# Ensure every imported match has its map and the catalog; cached files are reused.
if [[ "$SKIP_SETUP" != 1 && "$MATCH_COUNT" != 0 ]]; then
  while IFS= read -r SCENE; do
    [[ -n "$SCENE" ]] || continue
    log "Checking assets for $SCENE"
    "$PYTHON_BIN" -m ba_analyzer assets "$SCENE" >/dev/null
  done < <("$PYTHON_BIN" - "$DB" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
for (scene,) in con.execute("SELECT DISTINCT map_scene FROM matches WHERE map_scene != ''"):
    print(scene)
PY
)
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
