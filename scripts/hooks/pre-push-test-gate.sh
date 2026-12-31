#!/usr/bin/env bash
# pre-push: the real gate. Nothing red leaves this machine.
#
# Tier 2. The gate itself lives in scripts/test-gate.sh (digest → tier → tests
# → stamp) so it can also be run BY HAND before pushing — `make test-gate` — and
# the two paths can never drift. Prefer that: git opens the SSH connection to the
# remote before running this hook, and a long gate run inside the hook can
# outlive it (measured 2026-09-04: 34 min under load, GitHub closed the idle
# connection, and a GREEN gate still failed to push with SIGPIPE/exit 141).
#
# What the push accepts comes from git's ref list on stdin (`<local ref> <local sha>
# <remote ref> <remote sha>` per line): a tag push needs the full suite, a push to
# main accepts the docs tier but never the scoped one, any other branch accepts every
# tier (see scripts/test-gate.sh). No ref list — a wrapper that does not forward
# stdin — means the destination is unknown, so the full suite runs.
#
# Escape hatch (documented, deliberate): NOVA_SKIP_TEST_GATE=1 git push ...
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 0

[ "${NOVA_SKIP_TEST_GATE:-}" = "1" ] && {
  echo "pre-push: test gate SKIPPED by NOVA_SKIP_TEST_GATE=1" >&2; exit 0; }

REQUIRE=full
REFS=""
[ -t 0 ] || REFS=$(cat)
if [ -n "$REFS" ]; then
  REQUIRE=branch
  while read -r _lref lsha rref _rsha; do
    [ -n "$rref" ] || continue
    case "$lsha" in *[!0]*) ;; *) continue ;; esac   # a deletion sends no code
    case "$rref" in
      refs/tags/*) REQUIRE=full ;;
      refs/heads/main|refs/heads/master) [ "$REQUIRE" = branch ] && REQUIRE=main ;;
    esac
  done <<<"$REFS"
fi
# The gate tests the files checked out here, so a green run says nothing about any
# other commit. Refuse to push one, or to test files that are not committed.
if [ -n "$REFS" ] && [ -e .git ]; then
  while read -r _lref lsha rref _rsha; do
    [ -n "$rref" ] || continue
    case "$lsha" in *[!0]*) ;; *) continue ;; esac
    if [ "$(git rev-parse -q --verify "$lsha^{tree}")" != "$(git rev-parse -q --verify 'HEAD^{tree}')" ]; then
      echo "pre-push: $rref is not the checked-out commit. Check it out (or use its worktree) and push again." >&2
      exit 1
    fi
    if ! git diff --quiet HEAD --; then
      echo "pre-push: uncommitted changes would be tested instead of $rref. Commit or stash them first." >&2
      exit 1
    fi
    # An untracked module or fixture is read by the tests but is not pushed.
    if ! untracked=$(git ls-files --others --exclude-standard -- src tests scripts) \
        || [ -n "$untracked" ]; then
      echo "pre-push: untracked files would be tested but are not in $rref. Commit, remove or ignore them:" >&2
      echo "$untracked" >&2
      exit 1
    fi
  done <<<"$REFS"
fi
# A public push of tags alone may also use a recorded full pass of the same files (see
# test-gate.sh). Set on every push, so a variable left in a shell cannot widen another one.
TAG_PUSH=0
if [ -n "$REFS" ]; then
  while read -r _lref lsha rref _rsha; do
    [ -n "$rref" ] || continue
    case "$lsha" in *[!0]*) ;; *) continue ;; esac
    case "$rref" in
      refs/tags/*) TAG_PUSH=1 ;;
      *) TAG_PUSH=0; break ;;
    esac
  done <<<"$REFS"
fi
# Only the public history: the private one has its own rule for its public files.
common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || common=""
[ "$(basename "${common:-unknown}")" = ".git" ] || TAG_PUSH=0
export NOVA_GATE_PUBLIC_TAG_PUSH="$TAG_PUSH"
export NOVA_GATE_REQUIRE="$REQUIRE"
export NOVA_GATE_FROM_PUSH=1  # the gate refuses an unasked long run on this machine
echo "pre-push: this push accepts gate tier: $REQUIRE" >&2

START=$SECONDS
if ./scripts/test-gate.sh; then
  # If the suite actually ran (rather than hitting the stamp), the SSH
  # connection may already be dead even though the gate is green. Say so —
  # the stamp makes the retry instant, but only if the user knows to retry.
  if [ $((SECONDS - START)) -ge 120 ]; then
    cat >&2 <<'MSG'
pre-push: gate GREEN after a long run. If this push now fails with
"connection closed by remote host", the remote hung up while the gate ran —
just push again: the result is stamped and the re-run is skipped.
(Next time: run the AWS check first, then push.)
MSG
  fi
  exit 0
fi

cat >&2 <<'MSG'

pre-push: TEST GATE FAILED — push refused.

Fix the failures (re-check with `make test-gate`), or bypass deliberately with:
    NOVA_SKIP_TEST_GATE=1 git push ...
MSG
exit 1
