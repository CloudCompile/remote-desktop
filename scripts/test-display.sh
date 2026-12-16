#!/bin/sh
# A throwaway remote-desktop instance for tests: its own X display, its own
# state dir, its own port. Nothing it does can reach the desktop someone is
# using (#live-clipboard).
#
#   scripts/test-display.sh start     -> prints the URL and the display
# The default port (8123) and display (:99) are deliberately odd numbers nothing
# else on this box uses; RD_TEST_PORT and RD_TEST_DISPLAY override them.
#   scripts/test-display.sh stop      -> tears everything down
#
# Why this exists: a test that forgets RD_DISPLAY resolves to the configured
# default display, which on a deployed box is the live session. The app now
# refuses selection writes onto a live display, but the right habit is this
# script: a display of its own.
set -eu

DISP="${RD_TEST_DISPLAY:-:99}"
PORT="${RD_TEST_PORT:-8123}"
RFB="${RD_TEST_RFB_PORT:-5923}"
BASE="$(cd "$(dirname "$0")/.." && pwd)"
STATE="${RD_TEST_STATE:-${TMPDIR:-/tmp}/rd-test-$$}"
PY="${PYTHON:-python3}"

case "${1:-start}" in
start)
  mkdir -p "$STATE"
  if ! [ -S "/tmp/.X11-unix/X${DISP#:}" ]; then
    Xtigervnc "$DISP" -localhost=1 -rfbport "$RFB" -SecurityTypes None \
      -geometry 1280x800 -depth 24 -desktop "rd-test" >"$STATE/xvnc.log" 2>&1 &
    sleep 2
  fi
  ( cd "$BASE" && RD_PORT="$PORT" RD_BIND_HOST=127.0.0.1 RD_DISPLAY="$DISP" \
      VNC_HOST=127.0.0.1 VNC_PORT="$RFB" RD_STATE_DIR="$STATE/state" \
      RD_USERS_DIR="$STATE/users" RD_LOG_FILE="$STATE/rd.log" \
      "$PY" control.py >"$STATE/server.out" 2>&1 & echo $! >"$STATE/server.pid" )
  sleep 3
  printf 'display  %s (rfb %s)\n' "$DISP" "$RFB"
  printf 'url      http://127.0.0.1:%s\n' "$PORT"
  printf 'state    %s\n' "$STATE"
  printf 'stop     %s stop\n' "$0"
  ;;
stop)
  for pid in $(cat "$STATE"/server.pid 2>/dev/null) $(pgrep -f "vncport $RFB|rfbport $RFB" 2>/dev/null); do
    kill "$pid" 2>/dev/null || true
  done
  rm -rf "$STATE"
  echo "stopped"
  ;;
*)
  echo "usage: $0 start|stop" >&2
  exit 2
  ;;
esac
