#!/bin/sh
# run_demo.sh — end-to-end blackbox recorder demo (POSIX sh, no bash-isms)
# All 8 steps: capture bad run, validate, scan-secrets, replay, capture fixed
# run, diff, lineage, and verify (offline; sealing contacts a TSA only if
# novaseal.yaml sets tsa_url).
#
# Usage:
#   cd /path/to/novafabric
#   sh examples/blackbox_demo/run_demo.sh
#
# The script starts mock_llm_server.py in the background and stops it on exit.
# Set SKIP_VERIFY=1 to skip Step 8 (nova verify) in airgapped environments.
# Step 8 checks the seals only when both capsules are sealed; otherwise it prints
# NOT_EVALUATED. REQUIRE_VERIFIED=1 fails the demo unless both seals checked out.
# Capsules go to $NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules, else
# ~/.novafabric/capsules — the same default `nova capture` uses — passed to
# `nova capture --output-dir` explicitly so the capsule path is known exactly.
# Set PYTHON to choose the interpreter (default: python3, else python).
# Set DEMO_PORT to request a specific port; the default is an OS-assigned port.
set -eu

DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
NOVA="${NOVA:-nova}"
PYTHON="${PYTHON:-$(command -v python3 || command -v python || echo python)}"
DEMO_PORT="${DEMO_PORT:-0}"
export DEMO_PORT
CAPSULE_BASE="${NOVAFABRIC_CAPSULE_DIR:-${NOVAFABRIC_HOME:-$HOME/.novafabric}/capsules}"
# shellcheck source=capsule_path.sh
. "$DEMO_DIR/capsule_path.sh"

# ── helpers ────────────────────────────────────────────────────────────────
sep() { printf '\n────────────────────────────────────────────────────────────────────\n'; }
step() { sep; printf 'STEP %s — %s\n' "$1" "$2"; sep; }
die() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }
# The agent's own error is inside the capsule, so name the usual cause here.
die_capture() {
    if ! "$PYTHON" -c 'import openai' >/dev/null 2>&1; then
        die "$1: the demo agent needs the openai package, which $PYTHON cannot import. Install it with: $PYTHON -m pip install openai"
    fi
    die "$1"
}

# ── mock server ────────────────────────────────────────────────────────────
step "0" "Starting loopback mock LLM server (requested port $DEMO_PORT)"
READY_DIR=$(mktemp -d)
MOCK_PID=
cleanup() {
    if [ -n "$MOCK_PID" ]; then
        kill "$MOCK_PID" 2>/dev/null || true
        wait "$MOCK_PID" 2>/dev/null || true
    fi
    rm -rf "$READY_DIR"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
DEMO_READY_FILE="$READY_DIR/ready" "$PYTHON" "$DEMO_DIR/mock_llm_server.py" &
MOCK_PID=$!

# Only this child publishes readiness, after successfully binding its socket.
_tries=0
until test -s "$READY_DIR/ready"; do
    kill -0 "$MOCK_PID" 2>/dev/null || die "mock LLM server exited during startup"
    _tries=$((_tries + 1))
    test "$_tries" -lt 50 || die "mock LLM server did not start"
    sleep 0.2
done
kill -0 "$MOCK_PID" 2>/dev/null || die "mock LLM server exited during startup"
DEMO_PORT=$(cat "$READY_DIR/ready")
case "$DEMO_PORT" in
    ''|*[!0-9]*) die "invalid mock readiness port" ;;
esac
test "$DEMO_PORT" -gt 0 && test "$DEMO_PORT" -le 65535 || die "invalid mock readiness port"
export DEMO_PORT
printf 'Mock LLM ready on http://127.0.0.1:%s\n' "$DEMO_PORT"

export OPENAI_API_KEY=sk-demo-no-key-needed
export OPENAI_BASE_URL="http://127.0.0.1:$DEMO_PORT"
export NOVAFABRIC_SUGGEST=0

# ── step 1: capture bad run ────────────────────────────────────────────────
step "1" "Capture the bad run (agent recommends disabling rate-limiting)"
if BAD_CAPTURE=$("$NOVA" capture --output-dir "$CAPSULE_BASE" -- "$PYTHON" "$DEMO_DIR/agent.py" --mode bad 2>&1); then
    printf '%s\n' "$BAD_CAPTURE" >&2
else
    printf '%s\n' "$BAD_CAPTURE" >&2
    die_capture "bad-run capture failed"
fi
BAD_RUN=$(capsule_path "$CAPSULE_BASE" "$BAD_CAPTURE") \
    || die "No capsule found: nova capture printed no run_id, or $CAPSULE_BASE/<run_id> does not exist"
printf 'BAD_RUN=%s\n' "$BAD_RUN"

# verify decision.json was written
test -f outputs/decision.json || die "outputs/decision.json not found after bad run"
printf 'outputs/decision.json contents:\n'
cat outputs/decision.json

# ── step 2: validate capsule ───────────────────────────────────────────────
step "2" "Validate capsule schema"
"$NOVA" validate "$BAD_RUN"

# verify at least one model-call record was captured
MODEL_CALLS="$BAD_RUN/model-calls.jsonl"
test -f "$MODEL_CALLS" || die "model-calls.jsonl not found in capsule"
CALL_COUNT=$(wc -l < "$MODEL_CALLS")
test "$CALL_COUNT" -ge 1 || die "Expected ≥1 model-call record, got $CALL_COUNT"
printf 'model-calls.jsonl: %d record(s) captured\n' "$CALL_COUNT"

# ── step 3: scan secrets ───────────────────────────────────────────────────
step "3" "Scan capsule for secrets / redaction proof"
"$NOVA" scan-secrets "$BAD_RUN"

# ── step 4: replay ────────────────────────────────────────────────────────
step "4" "Forensic replay (read-only inspection, no subprocess)"
"$NOVA" replay "$BAD_RUN" --mode forensic

# ── step 5: capture fixed run ──────────────────────────────────────────────
step "5" "Capture the fixed run (agent recommends reducing max_connections)"
if FIXED_CAPTURE=$("$NOVA" capture --output-dir "$CAPSULE_BASE" -- "$PYTHON" "$DEMO_DIR/agent.py" --mode fixed 2>&1); then
    printf '%s\n' "$FIXED_CAPTURE" >&2
else
    printf '%s\n' "$FIXED_CAPTURE" >&2
    die_capture "fixed-run capture failed"
fi
FIXED_RUN=$(capsule_path "$CAPSULE_BASE" "$FIXED_CAPTURE") \
    || die "No capsule found: nova capture printed no run_id, or $CAPSULE_BASE/<run_id> does not exist"
printf 'FIXED_RUN=%s\n' "$FIXED_RUN"
"$NOVA" validate "$FIXED_RUN"
"$NOVA" scan-secrets "$FIXED_RUN"

# ── step 6: diff ──────────────────────────────────────────────────────────
step "6" "Diff bad run → fixed run (model response + decision.json changed)"
"$NOVA" diff "$BAD_RUN" "$FIXED_RUN"

# ── step 7: lineage ───────────────────────────────────────────────────────
step "7" "Lineage — provenance of the bad run"
BAD_RUN_ID=$(basename "$BAD_RUN")
"$NOVA" lineage provenance "$BAD_RUN_ID"
printf 'NOTE: lineage is informational until consumed assets are registered; it is not a proof of provenance completeness\n'

# ── step 8: verify (offline) ───────────────────────────────────────────────
# A seal is checked only when BOTH capsules carry one. Anything else is reported
# as NOT_EVALUATED, never as a pass; REQUIRE_VERIFIED=1 turns that into a failure.
PROOF_STATUS="NOT_EVALUATED (verification was not requested)"
PROOF_CHECKED=0
if [ "${SKIP_VERIFY:-0}" = "1" ]; then
    step "8" "SKIPPED — nova verify (set SKIP_VERIFY=0 to enable)"
elif [ -f "$BAD_RUN/.seal/manifest.dsse" ] && [ -f "$FIXED_RUN/.seal/manifest.dsse" ]; then
    step "8" "Check both capsule seals (offline; the signer's identity is a separate trust claim)"
    "$NOVA" verify "$BAD_RUN" || die "bad-run verification failed (use SKIP_VERIFY=1 only to explicitly skip verification)"
    "$NOVA" verify "$FIXED_RUN" || die "fixed-run verification failed"
    PROOF_STATUS="CHECKS_PASSED (consult the verifier output for signer trust and timestamp status)"
    PROOF_CHECKED=1
else
    step "8" "NOT_EVALUATED — one or both capsules are unsealed (run \`nova seal init\` before capture)"
    PROOF_STATUS="NOT_EVALUATED (one or both capsules have no seal)"
fi
if [ "${REQUIRE_VERIFIED:-0}" = "1" ] && [ "$PROOF_CHECKED" -ne 1 ]; then
    die "REQUIRE_VERIFIED=1 but the seals of both capsules were not checked successfully"
fi

sep
printf 'DEMO COMPLETE (capture and diff walkthrough; not a claim of replay fidelity)\n'
printf '  BAD_RUN:   %s\n' "$BAD_RUN"
printf '  FIXED_RUN: %s\n' "$FIXED_RUN"
printf '  PROOF:     %s\n' "$PROOF_STATUS"
sep
