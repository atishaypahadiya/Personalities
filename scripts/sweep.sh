#!/usr/bin/env bash
# Run the same review at several slot counts, starting a fresh server for each.
# Stop your usual server first; this one starts and stops its own.
#
#   scripts/sweep.sh                         # private/PLAN.md at 1 2 4 8 slots
#   SWEEP_ABOUT="meeting notes, for the team" scripts/sweep.sh notes.md 2 4
#   SWEEP_SERVE_ARGS="--ctx-per-slot 16384" scripts/sweep.sh

set -euo pipefail
cd "$(dirname "$0")/.."

INPUT="${1:-private/PLAN.md}"
[[ $# -gt 0 ]] && shift
if [[ -n "${SWEEP_ABOUT:-}" ]]; then
  ABOUT="$SWEEP_ABOUT"
elif [[ "$INPUT" == private/PLAN.md ]]; then
  ABOUT="a build plan for a local tool, for me"
else
  echo "set SWEEP_ABOUT to what $INPUT is and who it's for (council review needs --about)" >&2
  exit 2
fi
if [[ $# -gt 0 ]]; then SLOTS=("$@"); else SLOTS=(1 2 4 8); fi
PORT=8080
SEED=4242
LOG_DIR="runs/sweep-$(date +%Y-%m-%d-%H%M%S)"
SERVER_PID=""

stop_server() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID"
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  SERVER_PID=""
}
trap stop_server EXIT INT TERM

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port $PORT is in use; stop your server first" >&2
  exit 1
fi
mkdir -p "$LOG_DIR"

for n in "${SLOTS[@]}"; do
  echo "== $n slots"
  # shellcheck disable=SC2086
  scripts/serve.sh --slots "$n" --port "$PORT" ${SWEEP_SERVE_ARGS:-} >"$LOG_DIR/server-$n.log" 2>&1 &
  SERVER_PID=$!

  for _ in $(seq 180); do
    curl -sf "http://localhost:$PORT/health" >/dev/null 2>&1 && break
    kill -0 "$SERVER_PID" 2>/dev/null || { echo "server exited, see $LOG_DIR/server-$n.log" >&2; exit 1; }
    sleep 1
  done
  curl -sf "http://localhost:$PORT/health" >/dev/null || { echo "server not ready after 180s" >&2; exit 1; }

  uv run council review "$INPUT" --about "$ABOUT" --seed "$SEED" 2>&1 | tee "$LOG_DIR/review-$n.log"
  echo "$n slots: $(footprint -p "$SERVER_PID" 2>/dev/null | sed -n 2p | sed -E 's/.*Footprint: ([0-9]+ [A-Z]+).*/\1/')" \
    >>"$LOG_DIR/memory.txt"
  stop_server
done

echo
cat "$LOG_DIR/memory.txt"
echo
runs=$(grep -h '^run ' "$LOG_DIR"/review-*.log | awk '{print $2}' | xargs -n1 basename)
# shellcheck disable=SC2086
uv run council timings $runs | tee "$LOG_DIR/timings.md"
echo
echo "logs in $LOG_DIR. Start your usual server again with scripts/serve.sh"
