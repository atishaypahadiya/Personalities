#!/usr/bin/env bash
# Start llama-server for the council with parallel slots and prefix reuse.
#
#   scripts/serve.sh                       # defaults below
#   scripts/serve.sh --slots 8 --port 8081
#   scripts/serve.sh --model ~/models/other.gguf -- --temp 0.7   # extra llama-server args after --
#   scripts/serve.sh --dry-run             # print the command, don't run it

set -euo pipefail

MODEL="${HOME}/models/Qwen3.5-9B-Q6_K.gguf"
ALIAS=""                # default: file name without extension and quant suffix
PORT=8080
SLOTS=4                 # measured best on 24 GB; 8 x 24k runs out of GPU memory and generation stalls
CTX_PER_SLOT=24576      # chairman reads both rounds plus the work: ~16k for 11 seats, more with the bench
CHECKPOINT_STEP=1024    # hybrid models only reuse a cached prefix at checkpoints
REASONING=off
CACHE_RAM=0             # MiB; 0 turns off the RAM prompt cache, unused since slots are filled by restore
KEEP_IDLE=1             # keep warmed slots; llama-server's default clears idle slots under unified KV
DRY_RUN=0
ALLOW_NETWORK=0         # beyond loopback the work and the key cross the network as plain HTTP
MMPROJ=""
EXTRA=()

usage() {
  sed -n '2,7p' "$0" | sed -E 's/^# ?//'
  cat <<USAGE

Options (default):
  --model PATH            ($MODEL)
  --alias NAME            (file name without quant suffix)
  --port N                ($PORT)
  --slots N               ($SLOTS)
  --ctx-per-slot N        ($CTX_PER_SLOT)
  --checkpoint-step N     ($CHECKPOINT_STEP)
  --reasoning on|off|auto ($REASONING)
  --cache-ram MIB         ($CACHE_RAM)
  --mmproj PATH           (none) a vision projector, so pictures can be reviewed
  --clear-idle-slots      (off) use llama-server's default of clearing idle slots
  --allow-network         (off) let a --host after -- listen beyond this machine
  --dry-run
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --model)           MODEL="$2"; shift 2 ;;
    --alias)           ALIAS="$2"; shift 2 ;;
    --port)            PORT="$2"; shift 2 ;;
    --slots)           SLOTS="$2"; shift 2 ;;
    --ctx-per-slot)    CTX_PER_SLOT="$2"; shift 2 ;;
    --checkpoint-step) CHECKPOINT_STEP="$2"; shift 2 ;;
    --reasoning)       REASONING="$2"; shift 2 ;;
    --cache-ram)       CACHE_RAM="$2"; shift 2 ;;
    --mmproj)          MMPROJ="$2"; shift 2 ;;
    --clear-idle-slots) KEEP_IDLE=0; shift ;;
    --dry-run)         DRY_RUN=1; shift ;;
    --allow-network)   ALLOW_NETWORK=1; shift ;;
    -h|--help)         usage; exit 0 ;;
    --)                shift; EXTRA=("$@"); break ;;
    *)                 echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
done

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/personalities"

if [[ -z "$ALIAS" ]]; then
  ALIAS="$(basename "$MODEL" .gguf | tr '[:upper:]' '[:lower:]' \
    | sed -E 's/[-.](q[0-9][a-z0-9_]*|iq[0-9][a-z0-9_]*|f16|bf16|f32|mxfp4[a-z0-9_]*)$//')"
fi

refuse() {
  echo "$1 would let the work under review leave this machine;" >&2
  echo "pass --allow-network if that is what you want" >&2
  exit 2
}
# Every --host given is checked, not only the last: which one wins is llama-server's business.
HOST=127.0.0.1
for ((i = 0; i < ${#EXTRA[@]}; i++)); do
  case "${EXTRA[$i]}" in
    --host|--host=*)
      if [[ "${EXTRA[$i]}" == --host ]]; then h="${EXTRA[$((i + 1))]:-}"; else h="${EXTRA[$i]#--host=}"; fi
      [[ -n "$h" ]] || { echo "--host needs a value" >&2; exit 2; }
      HOST="$HOST,$h" ;;
    # A tunnel or remote compute sends the work away without opening a listener.
    --connect|--connect=*|--connect-code|--connect-code=*|--rpc|--rpc=*)
      [[ $ALLOW_NETWORK -eq 1 ]] || refuse "${EXTRA[$i]%%=*}" ;;
  esac
done
# llama-server listens on every address in a comma-separated --host; matching the whole string also refuses
# empty parts and newlines, whatever llama-server would make of them.
LOOPBACK='127(\.[0-9]{1,3}){3}|localhost|::1'
[[ "$HOST" =~ ^($LOOPBACK)(,($LOOPBACK))*$ ]] || [[ $ALLOW_NETWORK -eq 1 ]] || refuse "--host ${HOST#127.0.0.1,}"
for v in LLAMA_ARG_CONNECT LLAMA_ARG_CONNECT_CODE LLAMA_ARG_RPC; do
  [[ -z "${!v:-}" ]] || [[ $ALLOW_NETWORK -eq 1 ]] || refuse "$v in the environment"
done
# Another process could bind the same port and receive some of the app's requests; a stray
# LLAMA_API_KEY would be a second key that works alongside this launch's.
unset LLAMA_ARG_REUSE_PORT LLAMA_API_KEY

# On the command line so LLAMA_ARG_HOST in the environment can't widen it; a --host after -- still wins.
CMD=(llama-server
  -m "$MODEL" --alias "$ALIAS" --host 127.0.0.1 --port "$PORT"
  --jinja --reasoning "$REASONING"
  -np "$SLOTS" -kvu --kv-unified-per-slot "$CTX_PER_SLOT"
  --checkpoint-min-step "$CHECKPOINT_STEP" --cache-ram "$CACHE_RAM")
if [[ $KEEP_IDLE -eq 1 ]]; then CMD+=(--no-cache-idle-slots); fi
# The cap matches PICTURE_TOKENS in council/review.py, which holds that much room per picture.
if [[ -n "$MMPROJ" ]]; then CMD+=(--mmproj "$MMPROJ" --image-max-tokens 2048); fi
# Lets the app save one warmed slot and restore it into the others.
SLOT_DIR="$STATE_DIR/slots-$PORT"
CMD+=(--slot-save-path "$SLOT_DIR/")
# The server holds the work under review, so other users and web pages need this launch's key to read
# it. A file rather than --api-key keeps the key out of ps and the launch record; the council reads it.
KEY_FILE="$STATE_DIR/server-$PORT.key"
CMD+=(--api-key-file "$KEY_FILE")
CMD+=(${EXTRA[@]+"${EXTRA[@]}"})

if [[ $DRY_RUN -eq 1 ]]; then
  printf '%q ' "${CMD[@]}"; echo
  exit 0
fi

command -v llama-server >/dev/null || { echo "llama-server not found on PATH" >&2; exit 1; }

if [[ ! -f "$MODEL" ]]; then
  echo "model not found: $MODEL" >&2
  [[ "$MODEL" == /Volumes/* ]] && echo "(is the external drive plugged in?)" >&2
  exit 1
fi

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port $PORT is already in use:" >&2
  lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >&2
  echo "stop that process or pass --port" >&2
  exit 1
fi

# Saved slots are the work under review; llama-server inherits this umask through exec.
umask 077
mkdir -p "$STATE_DIR" "$SLOT_DIR"
chmod 700 "$STATE_DIR" "$SLOT_DIR"
# A rename replaces whatever sits at the key's path, a symlink included, and never leaves it half-written.
KEY_TMP=$(mktemp "$STATE_DIR/.key.XXXXXX")
trap 'rm -f "$KEY_TMP"' ERR
python3 -c 'import secrets; print(secrets.token_hex(32))' > "$KEY_TMP"
mv -f "$KEY_TMP" "$KEY_FILE"
# Record the exact launch command so each run can store what produced it.
# exec keeps this PID, so readers can check the file belongs to the live server.
python3 -c '
import json, sys, time
port, pid, path, *cmd = sys.argv[1:]
json.dump({"port": int(port), "pid": int(pid), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "argv": cmd}, open(path, "w"), indent=2)
' "$PORT" "$$" "$STATE_DIR/server-$PORT.json" "${CMD[@]}"

echo "serving $ALIAS on :$PORT with $SLOTS slots x $CTX_PER_SLOT ctx"
exec "${CMD[@]}"
