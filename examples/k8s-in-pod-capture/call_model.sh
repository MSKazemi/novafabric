#!/usr/bin/env bash
# A workload that is not Python: it makes a real model call that no capture hook can see.
set -euo pipefail

key="$(cat "$MODEL_KEY_FILE")"
body='{"model":"stand-in-model","messages":[{"role":"user","content":"PRIVATE-PROMPT"}]}'
exec 3<>"/dev/tcp/$MODEL_HOST/$MODEL_PORT"
printf 'POST /v1/chat/completions HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer %s\r\n' \
  "$MODEL_HOST" "$key" >&3
printf 'Content-Type: application/json\r\nContent-Length: %s\r\nConnection: close\r\n\r\n%s' \
  "${#body}" "$body" >&3
read -r -t 60 _ status _ <&3
[ "$status" = 200 ] || { echo "the model answered $status" >&2; exit 1; }
echo "shell done"
