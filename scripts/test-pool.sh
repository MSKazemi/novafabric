#!/usr/bin/env bash
# Run a command while holding this machine's test-pool lock: one parallel pytest
# pool per user at a time, whichever session, worktree or isolated HOME starts it.
#
#   ./scripts/test-pool.sh uv run pytest -n auto ...
#
# WHY. Two full xdist pools at once have ended in SIGKILL and a reboot on this class
# of machine, and concurrent sessions kept starting them because nothing told one
# session that another was mid-run. The load-aware worker count (test-workers.sh)
# sizes one pool; this lock stops the second one from starting. A waiting run says
# who holds the lock and then waits its turn.
#
#   NOVA_TEST_POOL_WAIT=<seconds>  give up after that long and exit 75 (EX_TEMPFAIL);
#                                  empty (the default) waits as long as it takes
#   NOVA_TEST_POOL_LOCK=<path>     a different lock file; "off" runs with no lock
#   NOVA_TEST_WORKERS_AUTO=default|gate
#                                  set by a caller that sized the pool itself
#                                  (scripts/test-workers.sh, plain or --gate). After a
#                                  wait the size is measured again: the one taken before
#                                  queueing saw the memory the previous pool was using.
#   NOVA_TEST_POOL_TIMEOUT=<seconds>
#                                  wall-clock limit for the command, counted from its start
#                                  (not from the wait for the lock) and checked once a second,
#                                  so it fires about that long after, sometimes a few seconds
#                                  late. On expiry the whole
#                                  process group is stopped (see below) and the wrapper
#                                  exits 124, as timeout(1) does. Empty: no limit.
#   NOVA_TEST_POOL_GRACE=<seconds> how long a stopped group gets to exit on SIGTERM
#                                  before SIGKILL (default 30)
#
# LIFECYCLE. The command runs in its own session and process group, so a signal aimed
# at the command's process group reaches every pytest controller and xdist worker.
# The wrapper traps TERM, INT, QUIT and HUP (and its own timeout), sends the same signal
# to the whole group, waits up to NOVA_TEST_POOL_GRACE seconds, then sends SIGKILL, and
# only then exits, which releases the lock: a second pool can no longer start while the
# first one's workers are still running. A second TERM, INT, QUIT or HUP while it waits
# skips the rest of the grace period and sends SIGKILL at once: a caller that signals
# both the wrapper and its group loses the grace period (signals sent back to back
# coalesce into one; signals even a millisecond apart count as two). When the command
# exits on its own, anything still alive in its group is named on stderr (a count) and
# killed. The exit status is the command's own: 128+N when a signal killed it, as bash
# reports. Exceptions: 124 when NOVA_TEST_POOL_TIMEOUT fired, and 128+N when the wrapper
# stopped a command that then exited 0 (an interrupted run is not a success).
#
# A caller that wants a time limit should pass NOVA_TEST_POOL_TIMEOUT. `timeout`
# without --foreground also works, but `timeout -k N` sends SIGKILL to the wrapper N
# seconds after its TERM, and a SIGKILL cannot be trapped: unless N exceeds
# NOVA_TEST_POOL_GRACE + 10, it can land while the wrapper is still inside its grace
# period and leave the group running with the lock free. `timeout --foreground` is the
# worst case: it signals only its direct child (this wrapper), never the group; a gate
# that did so at 3300 s left the pytest controller and its workers running for 7 more
# minutes while the next gate took the lock. The wrapper now stops the group when it
# receives that TERM, but a SIGKILL aimed at the wrapper itself still leaves it running.
#
# TERMINAL. setsid drops the controlling terminal, so the command cannot open
# /dev/tty (a getpass, git or ssh prompt fails with ENXIO). stdin, stdout and stderr
# are passed through, and Ctrl-C reaches the command because the wrapper forwards it;
# Ctrl-Z and a stop signal are not forwarded. Processes the command backgrounds from a
# non-interactive bash start with SIGINT ignored, so on Ctrl-C they live until the grace
# period ends and SIGKILL. A group member that is a zombie (a PID 1 that does not reap)
# counts as alive: the leftover message and a wait up to GRACE+10 s follow.
#
# The lock is a fixed path under /tmp, not $TMPDIR or $HOME, on purpose: sessions
# and isolated test runs override both, and a lock each run sees privately locks
# nothing. Nested calls (the gate runs `make test-fast`, which runs this) pass
# straight through via NOVA_TEST_POOL_HELD. The command runs with the lock's file
# descriptor closed, so a daemon a test leaves behind cannot keep the lock held.
# Guard: tests/docs/test_test_pool_lock.py.
set -uo pipefail

[ "$#" -gt 0 ] || { echo "usage: $0 <command> [args...]" >&2; exit 2; }

if [ "${NOVA_TEST_POOL_HELD:-}" = "1" ] || [ "${NOVA_TEST_POOL_LOCK:-}" = "off" ]; then
  exec "$@"
fi
if ! command -v flock >/dev/null 2>&1; then
  echo "test-pool: flock not found — running WITHOUT the shared one-pool lock" >&2
  exec "$@"
fi

WAIT="${NOVA_TEST_POOL_WAIT:-}"
case "$WAIT" in
  ''|*[!0-9]*) [ -n "$WAIT" ] && { echo "test-pool: NOVA_TEST_POOL_WAIT='$WAIT' is not a number" >&2; exit 2; } ;;
esac
TIMEOUT="${NOVA_TEST_POOL_TIMEOUT:-}"
case "$TIMEOUT" in
  '') ;;
  *[!0-9]*|0*) echo "test-pool: NOVA_TEST_POOL_TIMEOUT='$TIMEOUT' is not a positive number of seconds" >&2; exit 2 ;;
esac
GRACE="${NOVA_TEST_POOL_GRACE:-30}"
case "$GRACE" in
  ''|*[!0-9]*) echo "test-pool: NOVA_TEST_POOL_GRACE='$GRACE' is not a number" >&2; exit 2 ;;
esac

WORKER_ARGS=()
case "${NOVA_TEST_WORKERS_AUTO:-}" in
  ''|default) ;;
  gate) WORKER_ARGS=(--gate) ;;
  *) echo "test-pool: NOVA_TEST_WORKERS_AUTO='$NOVA_TEST_WORKERS_AUTO' is not default or gate" >&2; exit 2 ;;
esac

LOCK="${NOVA_TEST_POOL_LOCK:-/tmp/nova-test-pool-$(id -u).lock}"
HOLDER="$LOCK.holder"
if ! exec 9>>"$LOCK"; then
  echo "test-pool: cannot open $LOCK — running WITHOUT the shared one-pool lock" >&2
  exec "$@"
fi

if ! flock -n 9; then
  echo "test-pool: another test pool is running ($(cat "$HOLDER" 2>/dev/null || echo 'holder unknown')) — waiting for it" >&2
  if [ -n "$WAIT" ]; then
    flock -w "$WAIT" 9 || { echo "test-pool: still busy after ${WAIT}s — giving up" >&2; exit 75; }
  else
    flock 9
  fi
  echo "test-pool: lock acquired, starting" >&2
  if [ -n "${NOVA_TEST_WORKERS_AUTO:-}" ]; then
    WORKERS_BEFORE="${PYTEST_XDIST_AUTO_NUM_WORKERS:-unset}"
    if WORKERS_NOW="$("$(dirname "${BASH_SOURCE[0]}")/test-workers.sh" "${WORKER_ARGS[@]}")"; then
      export PYTEST_XDIST_AUTO_NUM_WORKERS="$WORKERS_NOW"
      echo "test-pool: sized again after the wait: workers $WORKERS_BEFORE -> $WORKERS_NOW (test-workers.sh ${WORKER_ARGS[*]:-default})" >&2
    else
      echo "test-pool: could not size the pool again; keeping workers $WORKERS_BEFORE" >&2
    fi
  fi
fi

printf 'pid %s since %s in %s\n' "$$" "$(date '+%F %T')" "$PWD" > "$HOLDER" 2>/dev/null || true

if ! command -v setsid >/dev/null 2>&1; then
  echo "test-pool: setsid not found — running WITHOUT process-group cleanup" >&2
  NOVA_TEST_POOL_HELD=1 "$@" 9>&-
  STATUS=$?
  : > "$HOLDER" 2>/dev/null || true
  exit "$STATUS"
fi

PGID=""
STOPPING=""
PENDING=""
ESCALATE=""

# The group exists only once setsid has run; until then the subshell is the one process,
# so a signal is sent to the group and to the pid (the pid alone covers that window).
_group_alive() { kill -0 -- "-$PGID" 2>/dev/null || kill -0 "$PGID" 2>/dev/null; }
_signal_group() { kill "-$1" -- "-$PGID" 2>/dev/null; kill "-$1" "$PGID" 2>/dev/null; return 0; }

_group_count() {
  local n
  n="$(pgrep -g "$PGID" 2>/dev/null | wc -l)" || n=""
  echo "${n:-?}"
}

# Send $1 to the whole group, give it GRACE seconds, then SIGKILL; wait (bounded) for it
# to be gone. Always returns 0: the caller reports, and the lock goes when we exit.
_stop_group() {
  local sig="$1" i
  _signal_group "$sig"
  for ((i = 0; i < GRACE * 10 && ${#ESCALATE} == 0; i++)); do
    _group_alive || return 0
    sleep 0.1
  done
  if [ -n "$ESCALATE" ]; then
    echo "test-pool: second signal — sending SIGKILL to process group $PGID now" >&2
  else
    echo "test-pool: process group $PGID ignored SIG$sig for ${GRACE}s — sending SIGKILL" >&2
  fi
  _signal_group KILL
  for ((i = 0; i < 100; i++)); do
    _group_alive || return 0
    sleep 0.1
  done
  echo "test-pool: process group $PGID is still not gone after SIGKILL (uninterruptible?) — releasing the lock anyway" >&2
  return 0
}

_on_signal() {
  if [ -z "$PGID" ]; then
    # Before the command exists there is no group to stop: act as soon as there is one.
    PENDING="$1"
    return 0
  fi
  if [ -n "$STOPPING" ]; then
    # A second signal while the group is being stopped means "now" (the sweep after a
    # normal exit included); only the timeout watcher's own tick does not count.
    case "$STOPPING:$1" in
      *:TIMEOUT) ;;
      *) ESCALATE=1 ;;
    esac
    return 0
  fi
  STOPPING="$1"
  case "$1" in
    TIMEOUT)
      echo "test-pool: command still running after ${TIMEOUT}s (NOVA_TEST_POOL_TIMEOUT) — stopping its process group" >&2
      _stop_group TERM ;;
    *)
      echo "test-pool: received SIG$1 — stopping the command's process group before releasing the lock" >&2
      _stop_group "$1" ;;
  esac
}

trap '_on_signal TERM' TERM
trap '_on_signal INT' INT
trap '_on_signal QUIT' QUIT
trap '_on_signal HUP' HUP
trap '_on_signal TIMEOUT' USR1

# Its own session, so one signal to the group reaches every descendant. Asynchronous
# commands start with INT and QUIT ignored and an ignored signal survives exec, which
# would make pytest ignore Ctrl-C: reset both. stdin is passed on (the default for a
# background command is /dev/null) and the lock fd is closed in the command.
( trap - INT QUIT; NOVA_TEST_POOL_HELD=1 exec setsid "$@" 9>&- ) <&0 &
PGID=$!
# A signal that arrived before PGID was known was only noted; act on it now.
[ -z "$PENDING" ] || _on_signal "$PENDING"

# The timeout watcher ticks once a second and leaves when the wrapper is gone, so a
# SIGKILLed wrapper does not leave it to signal a reused pid later.
WATCHER=""
if [ -n "$TIMEOUT" ] && [ -z "$STOPPING" ]; then
  bash -c 'trap "exit 0" TERM
    for ((i = 0; i < $1; i++)); do
      sleep 1 & wait "$!"
      kill -0 "$2" 2>/dev/null || exit 0
    done
    kill -USR1 "$2"' _ "$TIMEOUT" "$$" 9>&- &
  WATCHER=$!
fi

wait "$PGID"
STATUS=$?
if [ -n "$STOPPING" ]; then
  # The signal interrupted the wait above; the group is gone, so take the leader's own
  # status. Where the first wait had already collected it, this one reports 127: keep it.
  wait "$PGID" 2>/dev/null
  AGAIN=$?
  [ "$AGAIN" -eq 127 ] || STATUS=$AGAIN
fi

if [ -n "$WATCHER" ]; then
  kill "$WATCHER" 2>/dev/null
  wait "$WATCHER" 2>/dev/null
fi

if [ -z "$STOPPING" ] && _group_alive; then
  STOPPING=leftover
  echo "test-pool: the command exited ($STATUS) but $(_group_count) process(es) are still alive in its process group — stopping them" >&2
  _stop_group TERM
fi

case "$STOPPING" in
  '' | leftover) ;;
  TIMEOUT) STATUS=124 ;;
  TERM) [ "$STATUS" -ne 0 ] || STATUS=143 ;;
  INT) [ "$STATUS" -ne 0 ] || STATUS=130 ;;
  QUIT) [ "$STATUS" -ne 0 ] || STATUS=131 ;;
  HUP) [ "$STATUS" -ne 0 ] || STATUS=129 ;;
esac

: > "$HOLDER" 2>/dev/null || true
exit "$STATUS"
