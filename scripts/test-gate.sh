#!/usr/bin/env bash
# The push gate as a standalone, runnable-by-hand step: run the tests this tree's
# change needs and stamp the result so the next push is instant.
#
#   make test-gate            # or: ./scripts/test-gate.sh
#   dualgit ship "fix: ..."   # pre-push sees the stamp and pushes immediately
#
# TIERS. `scripts/testsel.py --mode gate` compares the tree with its merge base on
# origin/main and picks one tier (see GATE_TIERS there): none, docs (tests/docs plus
# every test that names a changed path), scoped (that plus the import closure of the
# changed Python), or full (`make test-fast`). Anything it cannot classify is full.
# NOVA_GATE_REQUIRE says what the push accepts:
#   branch  (default; a hand run) every tier
#   main    a push to main: `scoped` is upgraded to full — main gets no
#           import-closure guesses; a docs-only change still runs the docs tier
#   full    a tag push, or a push whose refs are unknown: always the full suite
# A public push of tags alone is also satisfied by a full pass recorded in the ledger for
# exactly these files, not only by this worktree's last stamp.
# CI runs the whole suite on every PR and on main regardless.
#
# WHY THIS EXISTS AS A SCRIPT AND NOT ONLY INSIDE THE pre-push HOOK
# (measured 2026-09-04): git opens the SSH connection to the remote BEFORE it
# runs pre-push. On a loaded box the in-hook gate took 34 minutes, GitHub closed
# the idle connection, and a *green* gate still failed to push (SIGPIPE, exit
# 141). Running the gate first — this script — and then pushing keeps the SSH
# window to seconds. The pre-push hook calls this same script, so the stamp,
# digest, and behavior cannot drift between the two paths.
#
# Result caching: `dualgit ship` pushes BOTH gitdirs; the stamp records a digest
# of the tree, and the tier it passed, so one identical tree pays the suite once.
# The stamp lives in the public gitdir on purpose: one tree, one digest, one stamp.
# It is found with `git rev-parse --absolute-git-dir`, because in a git worktree
# `.git` is a file and a hard-coded `.git/...` path could never be written — every
# worktree push used to re-run the whole suite inside the hook.
#
# ⚠ THE DIGEST MUST COVER EVERY INPUT THE SUITE READS, NOT JUST THE CODE.
# It used to be `find src tests scripts -name '*.py'` — Python sources only.
# That silently excluded almost everything the suite actually asserts against:
# pyproject.toml and uv.lock (dependency changes — the highest-risk class of
# all), collector/ (Go), ui/dashboard/ and packages/ (TypeScript), schemas/, the
# Makefile, .github/workflows/, every non-.py fixture, and the whole of docs/.
#
# The ~186 guards in tests/docs read exactly those files. So a docs-only or
# lockfile-only change left the digest untouched, the stamp still matched, and
# this script printed "already GREEN for this exact tree" about a tree the suite
# had never seen in that state. Measured 2026-09-04: after changing
# collector/go.mod, collector/go.sum and CHANGELOG.md, the old digest was
# byte-identical to the stamp and the gate skipped the run entirely.
#
# Hashing every tracked and untracked-but-not-ignored file instead costs 0.58 s
# over 4342 files, so the narrow key bought nothing that mattered.
set -uo pipefail
cd "$(dirname "$0")/.."

# GIT_DIR is unset here for the same reason it is unset around `make test-fast`
# below: git exports it to hooks, so the private pre-push would otherwise
# enumerate the PRIVATE index (17.9k files incl. design/, papers/, .claude/) and
# compute a different digest than the public push for one identical tree. That
# would quietly break the "one tree, one digest, one stamp" invariant above.
# Both file lists are sorted in the C locale: `sort` follows the caller's locale, and
# one unchanged tree then had a different digest per shell. A stamp or ledger entry
# written under a language locale before this is missed once; C and C.UTF-8 ones hold.
_tree_files() {
  env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE sh -c '
    git ls-files -z
    git ls-files -z --others --exclude-standard
  ' 2>/dev/null | LC_ALL=C sort -zu
}

# `--print-files` exists so the guard in tests/docs can assert what the digest
# actually covers. It prints the very list the digest is computed from below, so
# a future narrowing cannot pass the guard while changing the real cache key.
if [ "${1:-}" = "--print-files" ]; then
  _tree_files | tr '\0' '\n'
  exit 0
fi

_stamp_path() {
  local gitdir
  gitdir=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git rev-parse --absolute-git-dir 2>/dev/null) || return 1
  echo "$gitdir/nova-test-gate-passed"
}
# `--print-stamp-path` lets the guard prove the stamp is writable inside a git worktree.
if [ "${1:-}" = "--print-stamp-path" ]; then
  _stamp_path
  exit $?
fi

# Tier order; a stamp satisfies a push when it passed at least the tier now needed.
_rank() { case "$1" in none) echo 0 ;; docs) echo 1 ;; scoped) echo 2 ;; *) echo 3 ;; esac; }

REQUIRE="${NOVA_GATE_REQUIRE:-branch}"
case "$REQUIRE" in
  branch|main|full) ;;
  *) echo "test-gate: NOVA_GATE_REQUIRE='$REQUIRE' is not branch|main|full — treating it as full" >&2
     REQUIRE=full ;;
esac

# `_digest_of LISTER [ARGS]` hashes the files LISTER prints (NUL-separated).
_digest_of() {
  # Content alone misses a permission change: a script that lost or gained its
  # executable bit behaves differently, so the bit is part of the digest.
  {
    "$@" | xargs -0 sha256sum 2>/dev/null
    "$@" | while IFS= read -r -d '' f; do
      if [ -x "$f" ]; then printf 'x %s\n' "$f"; fi
    done
  } | sha256sum | cut -d' ' -f1
}
_digest() { _digest_of _tree_files; }

# --- One tree, one test run, across the two histories (ADR-0267 amendment, 2026-12-22) ---
# This folder carries two gits: .git (public) and .git-private (a superset). A private
# push lists the PRIVATE files, so its digest never equals the public one even when every
# public file is byte-identical to a tree that already passed; the product suite then ran
# a second time for nothing.
# A private push therefore also digests its PUBLIC files alone: those the public git's own
# ignore rules (.gitignore + .git/info/exclude) do not exclude, plus any the public index
# tracks. If a full pass is recorded for that digest, the product suite is satisfied, and
# only the changed private-only paths are selected (for a tag, nothing). Any mismatch falls back
# to the normal gate: the shortcut can only save a run, never skip one that differs.
_common_dir() {
  env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE \
    git rev-parse --path-format=absolute --git-common-dir 2>/dev/null
}
# The public gitdir when this worktree belongs to .git-private, else nothing (exit 1).
_public_gitdir() {
  local c; c=$(_common_dir) || return 1
  [ "$(basename "$c")" = ".git-private" ] && [ -d "$(dirname "$c")/.git" ] || return 1
  echo "$(dirname "$c")/.git"
}
_public_files() {
  local pub="$1" empty
  empty=$(mktemp -u)   # a missing index file reads as an empty index: every file is "other"
  {
    env -u GIT_DIR -u GIT_WORK_TREE GIT_INDEX_FILE="$empty" \
      git --git-dir="$pub" --work-tree=. ls-files -z --others --exclude-standard
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git --git-dir="$pub" ls-files -z \
      | while IFS= read -r -d '' f; do [ -e "$f" ] && printf '%s\0' "$f"; done
  } 2>/dev/null | LC_ALL=C sort -zu
}
# Full passes, keyed by digest, in the PUBLIC gitdir (local; on no remote).
_ledger_path() {
  local c pub
  if pub=$(_public_gitdir); then echo "$pub/nova-gate-evidence"; return 0; fi
  c=$(_common_dir) || return 1
  echo "$c/nova-gate-evidence"
}
_ledger_has_full() {
  local l; l=$(_ledger_path) || return 1
  [ -f "$l" ] && awk -v d="$1" '$1 == d && $2 == "full" { f = 1 } END { exit !f }' "$l"
}
_ledger_add_full() {  # one short line with O_APPEND: concurrent writers cannot interleave it
  local l; l=$(_ledger_path) || return 0
  printf '%s full %s %s gate\n' "$1" \
    "$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE git rev-parse HEAD 2>/dev/null || echo -)" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$l" 2>/dev/null || true
}

if [ "${1:-}" = "--print-digest" ]; then
  _digest
  exit 0
fi
# `--print-public-digest` prints the digest of this worktree's public files (a private
# worktree only), so the guard can prove it equals the public tree's own digest.
if [ "${1:-}" = "--print-public-digest" ]; then
  PUB=$(_public_gitdir) || { echo "test-gate: not a .git-private worktree" >&2; exit 2; }
  _digest_of _public_files "$PUB"
  exit 0
fi
if [ "${1:-}" = "--print-ledger-path" ]; then
  _ledger_path
  exit $?
fi
# `--ledger-has-full DIGEST` exits 0 only when a full pass is recorded for DIGEST.
if [ "${1:-}" = "--ledger-has-full" ]; then
  _ledger_has_full "${2:?--ledger-has-full needs a digest}"
  exit $?
fi
DIGEST=$(_digest)
STAMP=$(_stamp_path) || STAMP=""
STAMP_DIGEST=""
STAMP_TIER=""
if [ -n "$STAMP" ] && [ -f "$STAMP" ]; then
  read -r STAMP_DIGEST STAMP_TIER < "$STAMP"
  STAMP_TIER="${STAMP_TIER:-full}"   # a digest-only stamp predates tiers: it meant the full suite
fi
if [ "$STAMP_DIGEST" = "$DIGEST" ] && [ "$STAMP_TIER" = "full" ]; then
  echo "test-gate: already GREEN for this exact tree (stamp: full) — nothing to run" >&2
  exit 0
fi

# The stamp remembers only this worktree's last run; the ledger remembers every full pass. The
# push hook sets the variable only for a public push of tags alone, so a push that carries a
# branch or main is judged as before. Another digest or tier falls through to the normal gate.
if [ "$REQUIRE" = "full" ] && [ "${NOVA_GATE_PUBLIC_TAG_PUSH:-}" = 1 ] && _ledger_has_full "$DIGEST"; then
  echo "test-gate: a full pass is recorded for exactly these files — the tag push is satisfied" >&2
  exit 0
fi

# Without a venv (a fresh worktree) `uv run` creates one; --all-extras, because the
# suite imports extras that a bare `uv run` leaves out.
PY=".venv/bin/python"
[ -x "$PY" ] || PY="uv run --all-extras python"
PYTEST=".venv/bin/pytest"
[ -x "$PYTEST" ] || PYTEST="uv run --all-extras pytest"

PUB_GITDIR=""
PUB_DIGEST=""
COVERED=()
if PUB_GITDIR=$(_public_gitdir); then
  PUB_DIGEST=$(_digest_of _public_files "$PUB_GITDIR")
  if _ledger_has_full "$PUB_DIGEST"; then
    if [ "$REQUIRE" = "full" ]; then
      # A tag (or any push that needs the full suite) from the private history: the full suite
      # tests the published files only, and those passed it in full. Private-only files have no
      # suite of their own, so a rerun would repeat the product suite on identical files.
      echo "test-gate: the public files match a tree with a recorded full pass — the full suite is satisfied" >&2
      exit 0
    fi
    COVERED=(--covered-public-gitdir "$PUB_GITDIR")
    echo "test-gate: the public files match a tree with a recorded full pass — selecting only private-only changes" >&2
  fi
fi

TIER=full
SELECTION=""
if [ "$REQUIRE" != "full" ]; then
  SEL_ERR=$(mktemp)
  if SELECTION=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE \
                 $PY scripts/testsel.py --mode gate --require "$REQUIRE" "${COVERED[@]}" 2>"$SEL_ERR"); then
    TIER=$(head -n1 <<<"$SELECTION")
    echo "test-gate: selector — $(cat "$SEL_ERR")" >&2
  else
    echo "test-gate: the selector failed — running the full suite: $(cat "$SEL_ERR")" >&2
    TIER=full
  fi
  rm -f "$SEL_ERR"
  case "$TIER" in none|docs|scoped|full) ;; *) TIER=full ;; esac
fi
# Belt and braces: the selector already applied --require; never trust a scoped
# answer for main even if it did not.
if [ "$REQUIRE" = "main" ] && [ "$TIER" = "scoped" ]; then
  TIER=full
fi

if [ "$STAMP_DIGEST" = "$DIGEST" ] && [ "$(_rank "$STAMP_TIER")" -ge "$(_rank "$TIER")" ]; then
  echo "test-gate: already GREEN for this exact tree (stamp: $STAMP_TIER, needed: $TIER) — nothing to run" >&2
  exit 0
fi

# A push that needs the whole fast suite and has no evidence for this tree: the laptop is for coding,
# so do not start a long run unasked. Say what is missing and how to get it.
if [ "$TIER" = "full" ] && [ "${NOVA_GATE_FROM_PUSH:-}" = 1 ] && [ "${NOVA_GATE_LAPTOP_FULL:-}" != 1 ]; then
  echo "test-gate: this push needs the full suite and no recorded full pass matches its files." >&2
  echo "  Run the AWS check on the exact commit (ship-check.sh <branch> <full-sha>; it records the pass)," >&2
  echo "  then push again. To run the suite on this machine instead, set NOVA_GATE_LAPTOP_FULL=1 for the push." >&2
  exit 1
fi

_stamp() {
  # A full pass is evidence for its tree: recorded so the other history can reuse it.
  if [ "$TIER" = "full" ]; then
    if [ -n "$PUB_GITDIR" ]; then _ledger_add_full "$PUB_DIGEST"; else _ledger_add_full "$DIGEST"; fi
  fi
  if [ -n "$STAMP" ] && echo "$DIGEST $TIER" > "$STAMP" 2>/dev/null; then
    echo "test-gate: GREEN ($TIER) — stamped; the next push of this tree skips the re-run" >&2
  else
    echo "test-gate: GREEN ($TIER) — but the stamp could not be written to '${STAMP:-?}'" >&2
  fi
}

if [ "$TIER" = "none" ]; then
  echo "test-gate: nothing differs from the merge base — no tests to run" >&2
  _stamp
  exit 0
fi

# Gate-width workers: the gate is user-initiated and its wall-clock is what the
# user waits on, so it gets a floor of half the cores even on a loaded box —
# `nice` keeps it polite on CPU, and the memory cap still applies because swap,
# not CPU, is what actually kills this machine. A background Stop-hook run gets
# no such floor. The marker lets test-pool.sh size the pool again, with the same floor,
# if the gate waits behind another pool: the count measured now would see that pool's memory.
if [ -z "${PYTEST_XDIST_AUTO_NUM_WORKERS:-}" ]; then
  export PYTEST_XDIST_AUTO_NUM_WORKERS="$(./scripts/test-workers.sh --gate)"
  export NOVA_TEST_WORKERS_AUTO=gate
fi

# ⚠ GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE are unset deliberately.
#
# git exports GIT_DIR to its hooks. This tree is dual-git, so `git --git-dir=.git-private
# push` runs this gate with GIT_DIR=.git-private, and every test that shells out to
# `git ls-files` then inspects the PRIVATE index — 17.8k files including design/, papers/
# and .claude/ — while asserting properties of the PUBLIC tree. ~25 guards fail at once,
# correctly reporting private paths and the maintainer's home directory as leaks that are
# not leaks. Measured 2026-09-03: the private push could never pass its own gate.
#
# Unsetting them makes the suite see the default .git (public), which is what
# "publicly tracked" means in those guards, and matches how the suite runs everywhere else.
CLEAN_ENV=(env -u FORCE_COLOR -u COLORTERM -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE
           -u NOVA_GATE_PUBLIC_TAG_PUSH)

if [ "$TIER" = "full" ]; then
  echo "test-gate: running make test-fast with $PYTEST_XDIST_AUTO_NUM_WORKERS workers (sized again if it waits for the pool)" >&2
  if "${CLEAN_ENV[@]}" nice -n 10 make test-fast >&2; then
    _stamp
    exit 0
  fi
else
  mapfile -t FILES < <(tail -n +2 <<<"$SELECTION")
  echo "test-gate: running the $TIER tier — ${#FILES[@]} test file(s), $PYTEST_XDIST_AUTO_NUM_WORKERS workers" >&2
  # shellcheck disable=SC2086
  if "${CLEAN_ENV[@]}" nice -n 10 ./scripts/test-pool.sh $PYTEST -n auto --dist=loadgroup \
       --benchmark-disable -q -m "not container" "${FILES[@]}" >&2; then
    _stamp
    exit 0
  fi
fi

echo "test-gate: FAILED ($TIER) — the tree is red, nothing was stamped" >&2
exit 1
