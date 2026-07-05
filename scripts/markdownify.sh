#!/usr/bin/env bash
# ============================================================================
# markdownify.sh — one-command launcher for the local/LAN Markdownify stack.
#
# Brings up three services in order and waits until each is healthy:
#   1. whisper  (faster-whisper, CPU)  :8123   — audio/audiobook transcription
#   2. api      (FastAPI/uvicorn)      :7878   — orchestrator, points at whisper
#   3. web      (static UI)            :5173   — the browser app
#
# Designed to be launched by NVIDIA Sync (or any launcher / cron / systemd):
# it is idempotent (stops anything already running first), fully detached
# (survives the launcher exiting), and reports the URL to open.
#
# Usage:
#   scripts/markdownify.sh [start|run|stop|restart|status|logs]
#   (no argument = start)
#
#   start    bring the stack up, wait for health, then return (launcher button)
#   run      bring it up and stay in the foreground streaming logs; Ctrl-C / a
#            launcher "stop" tears the whole stack down cleanly (long-lived app)
#
# Config via environment (all optional):
#   BIND=0.0.0.0            interface to bind (0.0.0.0 = LAN, 127.0.0.1 = local-only)
#   API_PORT=7878  WEB_PORT=5173  WHISPER_PORT=8123
#   WHISPER_MODEL=large-v3 distil-large-v3 (faster, English) | base.en (fastest)
#   START_WHISPER=1        set 0 to skip transcription server (ebooks/video-captions still work)
#   AUTH_DISABLED=true     LAN/family mode. Unset + set CF_TEAM_DOMAIN for the authenticated deploy.
# ============================================================================
set -uo pipefail

# --- resolve the repo root from this script's location -----------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RUN_DIR="$ROOT/.run"
mkdir -p "$RUN_DIR"

# --- config with defaults ----------------------------------------------------
BIND="${BIND:-0.0.0.0}"
API_PORT="${API_PORT:-7878}"
WEB_PORT="${WEB_PORT:-5173}"
WHISPER_PORT="${WHISPER_PORT:-8123}"
WHISPER_MODEL="${WHISPER_MODEL:-large-v3}"
START_WHISPER="${START_WHISPER:-1}"
# The API serves the UI on API_PORT (single origin), so the standalone static
# server is only needed for the dev two-port flow. Off by default; set 1 to run it.
START_WEB="${START_WEB:-0}"
AUTH_DISABLED="${AUTH_DISABLED:-true}"

# ~/.local/bin holds pandoc / yt-dlp on this box
export PATH="$HOME/.local/bin:$PATH"

VENV_PY="$ROOT/apps/api/.venv/bin/python"
VENV_UVICORN="$ROOT/apps/api/.venv/bin/uvicorn"
WHISPER_URL="http://127.0.0.1:$WHISPER_PORT/v1"

# LAN origins the API accepts (CORS): localhost + this host's IP + hostname
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
UI_ORIGIN="http://localhost:$WEB_PORT,http://127.0.0.1:$WEB_PORT"
[ -n "$LAN_IP" ] && UI_ORIGIN="$UI_ORIGIN,http://$LAN_IP:$WEB_PORT"
UI_ORIGIN="$UI_ORIGIN,http://$(hostname):$WEB_PORT"

c_g="\033[32m"; c_y="\033[33m"; c_r="\033[31m"; c_0="\033[0m"
say() { printf "%b\n" "$*"; }

# --- process helpers ---------------------------------------------------------
pidfile() { echo "$RUN_DIR/$1.pid"; }
logfile() { echo "$RUN_DIR/$1.log"; }

is_running() {  # $1 = service name
  local pf; pf="$(pidfile "$1")"
  [ -f "$pf" ] && kill -0 "$(cat "$pf")" 2>/dev/null
}

start_svc() {   # $1 = name ; rest = command
  local name="$1"; shift
  if is_running "$name"; then
    say "  $name already running (pid $(cat "$(pidfile "$name")"))"
    return 0
  fi
  # setsid + nohup => fully detached from the launcher's session
  setsid nohup "$@" >"$(logfile "$name")" 2>&1 < /dev/null &
  echo $! > "$(pidfile "$name")"
}

wait_health() { # $1 = url ; $2 = label ; $3 = seconds
  local url="$1" label="$2" secs="${3:-30}" i
  for ((i = 0; i < secs; i++)); do
    curl -fsS -m 2 "$url" >/dev/null 2>&1 && { say "  ${c_g}✓${c_0} $label"; return 0; }
    sleep 1
  done
  say "  ${c_r}✗${c_0} $label did not become healthy in ${secs}s (see $(logfile "$label"))"
  return 1
}

stop_svc() {    # $1 = name
  local pf; pf="$(pidfile "$1")"
  if [ -f "$pf" ]; then
    local pid; pid="$(cat "$pf")"
    if kill -0 "$pid" 2>/dev/null; then
      # kill the whole process group (uvicorn reload spawns children)
      kill -TERM "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
      for _ in 1 2 3 4 5; do kill -0 "$pid" 2>/dev/null || break; sleep 0.4; done
      kill -KILL "-$pid" 2>/dev/null || true
    fi
    rm -f "$pf"
  fi
}

# --- prerequisites -----------------------------------------------------------
preflight() {
  local ok=1
  [ -x "$VENV_UVICORN" ] || { say "${c_r}missing${c_0} apps/api/.venv — run: make setup"; ok=0; }
  command -v pandoc   >/dev/null || say "${c_y}warn${c_0} pandoc not found — EPUB/DOCX conversion will fail"
  command -v pdftotext >/dev/null || say "${c_y}warn${c_0} pdftotext not found — PDF conversion will fail"
  command -v yt-dlp   >/dev/null || say "${c_y}warn${c_0} yt-dlp not found — video/YouTube will fail"
  [ "$ok" = 1 ]
}

# --- actions -----------------------------------------------------------------
do_start() {
  preflight || return 1
  say "Starting Markdownify  (bind $BIND · api :$API_PORT · web :$WEB_PORT)"

  if [ "$START_WHISPER" = 1 ]; then
    if "$VENV_PY" -c 'import faster_whisper' 2>/dev/null || python3 -c 'import faster_whisper' 2>/dev/null; then
      # prefer whichever python has faster_whisper (system here)
      local PY; PY=python3; "$VENV_PY" -c 'import faster_whisper' 2>/dev/null && PY="$VENV_PY"
      WHISPER_MODEL="$WHISPER_MODEL" WHISPER_PORT="$WHISPER_PORT" WHISPER_HOST=127.0.0.1 \
        start_svc whisper "$PY" "$ROOT/apps/whisper/server.py" --preload
      say "  whisper: loading $WHISPER_MODEL (first run downloads weights)…"
    else
      say "  ${c_y}skip${c_0} whisper — faster_whisper not importable; audio will 501"
    fi
  fi

  ( cd "$ROOT/apps/api" && \
    AUTH_DISABLED="$AUTH_DISABLED" UI_ORIGIN="$UI_ORIGIN" VLLM_BASE_URL="$WHISPER_URL" \
    exec "$VENV_UVICORN" app.main:app --host "$BIND" --port "$API_PORT" ) &
  # the subshell above is the api process group leader
  echo $! > "$(pidfile api)"

  [ "$START_WEB" = 1 ] && \
    start_svc web python3 -m http.server "$WEB_PORT" --bind "$BIND" --directory "$ROOT/apps/web"

  say "Waiting for health…"
  wait_health "http://127.0.0.1:$API_PORT/healthz" api 30
  [ "$START_WEB" = 1 ] && wait_health "http://127.0.0.1:$WEB_PORT/" web 10 || true
  # whisper loads its model in the background (large-v3 first run = a few minutes).
  # Don't block the launcher on it — the UI opens now; audio is ready once it loads.
  if [ "$START_WHISPER" = 1 ] && is_running whisper; then
    if curl -fsS -m 2 "http://127.0.0.1:$WHISPER_PORT/health" >/dev/null 2>&1; then
      say "  ${c_g}✓${c_0} whisper"
    else
      say "  ${c_y}…${c_0} whisper loading ($WHISPER_MODEL) — audio/audiobook ready shortly"
    fi
  fi

  local host="${LAN_IP:-localhost}" openport="$API_PORT"
  [ "$START_WEB" = 1 ] && openport="$WEB_PORT"
  say ""
  say "${c_g}Markdownify is up.${c_0}  Open:  ${c_g}http://$host:$openport${c_0}"
  [ "$AUTH_DISABLED" = "true" ] && say "${c_y}note:${c_0} auth disabled (LAN/family mode) — anyone on the network can use it."
  say "logs: $RUN_DIR/{whisper,api,web}.log   ·   stop: $0 stop"
}

do_stop() {
  say "Stopping Markdownify…"
  stop_svc web; stop_svc api; stop_svc whisper
  # belt-and-suspenders: free the ports if something stray holds them
  for p in "$API_PORT" "$WEB_PORT" "$WHISPER_PORT"; do
    fuser -k "${p}/tcp" 2>/dev/null || true
  done
  say "stopped."
}

do_status() {
  local host="${LAN_IP:-localhost}" openport="$API_PORT"
  [ "$START_WEB" = 1 ] && openport="$WEB_PORT"
  for s in whisper api web; do
    if is_running "$s"; then
      say "  ${c_g}●${c_0} $s (pid $(cat "$(pidfile "$s")"))"
    else
      say "  ${c_r}○${c_0} $s (not running)"
    fi
  done
  say "url: http://$host:$openport"
}

do_run() {
  # foreground mode: start, then block streaming logs; any exit stops the stack
  trap 'say ""; do_stop; exit 0' INT TERM
  do_start || { do_stop; exit 1; }
  say ""
  say "streaming logs — Ctrl-C (or launcher stop) shuts everything down."
  tail -n 5 -F "$RUN_DIR"/whisper.log "$RUN_DIR"/api.log "$RUN_DIR"/web.log &
  local tpid=$!
  # wait until the api process exits, then tear down
  while is_running api; do sleep 2; done
  kill "$tpid" 2>/dev/null || true
  do_stop
}

case "${1:-start}" in
  start)   do_start ;;
  run)     do_run ;;
  stop)    do_stop ;;
  restart) do_stop; sleep 1; do_start ;;
  status)  do_status ;;
  logs)    tail -n 40 -F "$RUN_DIR"/*.log ;;
  *) echo "usage: $0 [start|run|stop|restart|status|logs]"; exit 2 ;;
esac
