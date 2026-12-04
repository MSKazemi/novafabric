#!/usr/bin/env bash
# Write a NEW golden-capsule compatibility fixture (#225).
#
#   scripts/gen_golden_capsule.sh --pypi 0.109.0 [dest-dir]
#       capsules written by the RELEASED novafabric==0.109.0 wheel from PyPI
#       -> tests/fixtures/golden-capsule/v0.109.0-evidence-lab
#   scripts/gen_golden_capsule.sh --tree [dest-dir]
#       capsules written by a wheel of the git-tracked tree; the directory is named by
#       `git describe --tags --exact-match` on a clean tagged commit, otherwise by the
#       `git describe --tags --dirty` string (e.g. v0.109.0-59-gf83ba877), never as a release
#
# Who writes what:
#   - the two sealed capsules (and the second, unrelated local CA) are written by the version
#     under test: the PyPI release, or the tree build;
#   - the EvidenceLab harness that drives them, and expected/*.json, come from the CURRENT
#     tracked tree: expected/ records what today's `nova verify --json` / `nova diff --json`
#     report for those old bytes, so the test catches a later change to that output.
#
# What it does, all offline except the one PyPI download, no API key:
#   1. copies the git-TRACKED files to a fresh `mktemp -d` work dir;
#   2. builds the writer venv (PyPI wheel with constraints from that tag's uv.lock, or the tree
#      wheel with today's uv.lock) and, for --pypi, a reference venv with today's tree wheel;
#   3. runs the EvidenceLab walkthrough signed-offline --require-verified under `env -i`, in a
#      user namespace whose hostname is "golden-fixture" (env.lock records a hash of the
#      hostname, and a short hostname hash is easy to reverse);
#   4. copies the two sealed capsules plus the PUBLIC local-CA certificate, and one unrelated
#      local CA certificate for the wrong-CA test, never a private key;
#   5. writes expected/ and MANIFEST.json with tests/_golden_capsule.py, and refuses the fixture
#      if it contains $HOME, $USER, the git user name or email, the real hostname or its hash,
#      the repo path, or a private-key marker.
#
# The work dir holds both local CAs' private keys; an EXIT trap deletes it on every exit, and
# deletes a partly written destination unless the last step succeeded.
#
# Never rewrite an existing fixture directory: compatibility means the OLD bytes keep passing.
# A capture-format change gets a new directory next to the old ones.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
FIXED_HOSTNAME=golden-fixture
SCENARIO=service-incident-v1

die() { echo "gen_golden_capsule: $*" >&2; exit 1; }
usage() { die "usage: $0 --pypi <version> [dest-dir] | --tree [dest-dir]"; }

MODE="${1:-}"
case "$MODE" in
  --pypi)
    PYPI_VERSION="${2:-}"
    [[ "$PYPI_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || usage
    shift 2 ;;
  --tree) shift ;;
  *) usage ;;
esac
DEST_ARG="${1:-}"

for tool in uv git unshare tar sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
unshare -r -u true 2>/dev/null || die "unshare -r -u is not permitted here (needs unprivileged user namespaces)"

# Provenance by git TREE id (content-addressed, so it outlives a rebased commit), and a dirty
# flag scoped to that path: the harness (examples/evidence_lab) and today's src/ for expected/.
tree_id() { git -C "$REPO" rev-parse "HEAD:$1"; }
is_dirty() { [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no -- "$@")" ]; }
REPO_DIRTY=0; is_dirty . && REPO_DIRTY=1
PROVENANCE=(--harness-tree "$(tree_id examples/evidence_lab)"
  --reference-src-tree "$(tree_id src)" --reference-describe "$(git -C "$REPO" describe --tags --dirty)")
is_dirty examples/evidence_lab && PROVENANCE+=(--harness-dirty)
is_dirty src pyproject.toml uv.lock && PROVENANCE+=(--reference-src-dirty)

if [ "$MODE" = --pypi ]; then
  TAG="v$PYPI_VERSION"
  git -C "$REPO" rev-parse -q --verify "refs/tags/$TAG" >/dev/null \
    || die "tag $TAG is not in this clone (git fetch --tags): its uv.lock pins the release's dependencies"
  LABEL="$TAG"
else
  if LABEL="$(git -C "$REPO" describe --tags --exact-match 2>/dev/null)" && [ "$REPO_DIRTY" -eq 0 ]; then
    :  # a clean, tagged commit: the label is the release tag
  else
    LABEL="$(git -C "$REPO" describe --tags --dirty)" || die "git describe found no tag"
  fi
fi
DEST="${DEST_ARG:-$REPO/tests/fixtures/golden-capsule/$LABEL-evidence-lab}"
[ -e "$DEST" ] && die "$DEST exists; fixtures are never rewritten (pick a new directory)"

WORK="$(mktemp -d /tmp/nf-golden.XXXXXXXX)"
DEST_CREATED=0
FINISHED=0
cleanup() {
  rm -rf "$WORK"
  if [ "$FINISHED" -ne 1 ] && [ "$DEST_CREATED" -eq 1 ]; then
    rm -rf "$DEST"
    echo "gen_golden_capsule: removed the partial $DEST" >&2
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM
mkdir -p "$WORK/src" "$WORK/dist" "$WORK/home" "$WORK/other-home" "$WORK/finalize"

echo "[1/5] copying the tracked tree to $WORK/src"
# Tracked files that exist on disk (a tracked file deleted in the worktree is not copied).
(cd "$REPO" && git ls-files -z | while IFS= read -r -d '' f; do
  if [ -e "$f" ] || [ -L "$f" ]; then printf '%s\0' "$f"; fi
done | tar --null -T - -cf -) | tar -xf - -C "$WORK/src"

echo "[2/5] building the venvs (Python 3.12)"
uv build -q --wheel --out-dir "$WORK/dist/tree" "$WORK/src"
(cd "$WORK/src" && uv export -q --frozen --all-extras --no-emit-project --no-hashes -o "$WORK/tree-constraints.txt")
uv venv -q --python 3.12 "$WORK/ref"
uv pip install -q --python "$WORK/ref/bin/python" -c "$WORK/tree-constraints.txt" "$WORK"/dist/tree/novafabric-*.whl
if [ "$MODE" = --pypi ]; then
  mkdir -p "$WORK/tag"
  git -C "$REPO" archive "$TAG" pyproject.toml uv.lock | tar -xf - -C "$WORK/tag"
  (cd "$WORK/tag" && uv export -q --frozen --all-extras --no-emit-project --no-hashes -o "$WORK/writer-constraints.txt")
  uv venv -q --seed --python 3.12 "$WORK/writer"
  "$WORK/writer/bin/python" -m pip download -q --no-deps --only-binary=:all: \
    "novafabric==$PYPI_VERSION" -d "$WORK/dist/pypi"
  set -- "$WORK"/dist/pypi/novafabric-*.whl
  [ "$#" -eq 1 ] && [ -f "$1" ] || die "expected one novafabric wheel from PyPI, found: $*"
  WRITER_WHEEL="$1"
  uv pip install -q --python "$WORK/writer/bin/python" -c "$WORK/writer-constraints.txt" \
    "$WRITER_WHEEL" openai pyyaml
  WRITER_ORIGIN=pypi
else
  WRITER_WHEEL="$(ls "$WORK"/dist/tree/novafabric-*.whl)"
  uv pip install -q --python "$WORK/ref/bin/python" -c "$WORK/tree-constraints.txt" openai pyyaml
  ln -s "$WORK/ref" "$WORK/writer"
  WRITER_ORIGIN=tree
fi
WRITER_VERSION="$("$WORK/writer/bin/python" -c 'import importlib.metadata as m; print(m.version("novafabric"))')"
if [ "$MODE" = --pypi ] && [ "$WRITER_VERSION" != "$PYPI_VERSION" ]; then
  die "installed novafabric $WRITER_VERSION, not the requested $PYPI_VERSION"
fi
WRITER_SHA="$(sha256sum "$WRITER_WHEEL" | cut -d' ' -f1)"
PY_VERSION="$("$WORK/writer/bin/python" -c 'import platform; print(platform.python_version())')"

echo "[3/5] capturing the EvidenceLab pair with novafabric $WRITER_VERSION ($WRITER_ORIGIN) as host '$FIXED_HOSTNAME'"
unshare -r -u /bin/sh -c '
  hostname "$1" && exec env -i PATH="$2/writer/bin:/usr/bin:/bin" HOME="$2/home" LANG=C.UTF-8 TZ=UTC \
    "$2/writer/bin/python" "$2/src/examples/evidence_lab/run.py" --scenario "$3" \
    --profile signed-offline --require-verified --output-dir "$2/out"
' sh "$FIXED_HOSTNAME" "$WORK" "$SCENARIO" > "$WORK/walkthrough.log" 2>&1 \
  || { tail -30 "$WORK/walkthrough.log" >&2; die "walkthrough failed"; }
env -i PATH="$WORK/writer/bin:/usr/bin:/bin" HOME="$WORK/other-home" \
  "$WORK/writer/bin/nova" seal init --home "$WORK/other-home/.novafabric" > /dev/null

echo "[4/5] copying capsules and public CA certificates to $DEST"
DEST_CREATED=1
mkdir -p "$DEST/trust"
for run in unsafe corrected; do
  set -- "$WORK/out/$run/capsules"/*
  [ "$#" -eq 1 ] && [ -d "$1" ] || die "expected exactly one $run capsule, found: $*"
  cp -a "$1" "$DEST/$run"
done
cp "$WORK/out/trust/local-seal-ca.crt.pem" "$DEST/trust/local-seal-ca.crt"
cp "$WORK/other-home/.novafabric/keys/novaseal/ca.crt.pem" "$DEST/trust/other-local-ca.crt"

echo "[5/5] writing expected/ (today's nova) and MANIFEST.json, leak scan"
REAL_HOST="$(hostname)"
REAL_HASH="$(printf %s "$REAL_HOST" | sha256sum | cut -c1-16)"
FORBID=(--forbid "$HOME" --forbid "${USER:-}" --forbid "$REAL_HOST" --forbid "$REAL_HASH" --forbid "$REPO")
for key in user.name user.email; do
  value="$(git -C "$REPO" config "$key" || true)"
  [ -n "$value" ] && FORBID+=(--forbid "$value")
done
env -i PATH="$WORK/ref/bin:/usr/bin:/bin" HOME="$WORK/finalize" \
  "$WORK/ref/bin/python" "$REPO/tests/_golden_capsule.py" finalize "$DEST" \
  --nova "$WORK/ref/bin/nova" --work "$WORK/finalize" --label "$LABEL" \
  --writer-origin "$WRITER_ORIGIN" --writer-version "$WRITER_VERSION" \
  --writer-wheel "$(basename "$WRITER_WHEEL")" --writer-wheel-sha256 "$WRITER_SHA" \
  "${PROVENANCE[@]}" --python "$PY_VERSION" "${FORBID[@]}" \
  || die "finalize refused the fixture; nothing was kept"
FINISHED=1
echo "wrote $DEST (capsules by novafabric $WRITER_VERSION from $WRITER_ORIGIN)"
