#!/usr/bin/env bash
# Collect a published release with the real tools, then verify and install it with no network.
#
#   usage: smoke_airgap_release.sh X.Y.Z [--with-images]
#
# Needs uv, cosign 3.x, git, a python3.12 with pip and venv (PYTHON=...), and a way to make a
# network namespace (scripts/loopback_only.sh). --with-images also needs Docker: it loads the
# collected NovaFabric image into this host's Docker, which must not hold that tag yet, and
# removes it at the end. Everything else happens in a new temporary directory, removed at the
# end. The collecting step is the only one with a network. Exit 0 only when every step passed.
set -euo pipefail
VERSION=${1:?usage: $0 X.Y.Z [--with-images]}
IMAGES=${2:-}
case "$IMAGES" in "" | --with-images) ;; *) echo "unknown option $IMAGES" >&2; exit 64 ;; esac
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PYTHON=$(command -v "${PYTHON:-python3.12}")
case "$(uname -m)" in
  x86_64) PLATFORM=linux/amd64 ;;
  aarch64) PLATFORM=linux/arm64 ;;
  *) echo "no collection for $(uname -m)" >&2; exit 64 ;;
esac
TAG=ghcr.io/mskazemi/novafabric:$VERSION
if [ -n "$IMAGES" ] && docker image inspect "$TAG" >/dev/null 2>&1; then
  echo "$TAG is already in this Docker; it would hide a bad archive. Not run." >&2
  exit 64
fi
LOADED=
WORK=$(mktemp -d "${TMPDIR:-/tmp}/nova-airgap-smoke.XXXXXX")
cleanup() {
  [ -z "$LOADED" ] || docker image rm "$TAG" >/dev/null || true
  rm -rf -- "$WORK"
}
trap cleanup EXIT
step() { printf '\n== %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

collect() {
  (cd "$HERE/.." && uv run --no-dev python scripts/collect_airgap_release.py \
    --version "$VERSION" --platform "$PLATFORM" --pip-python "$PYTHON" --out "$WORK/airgap" "$@")
}

step "a licence that is not permissive is refused by default"
rc=0
collect > "$WORK/refused.txt" 2>&1 || rc=$?
cat "$WORK/refused.txt"
[ "$rc" -eq 1 ] || fail "expected exit 1, got $rc"
grep -q -- "--accept-licence certifi" "$WORK/refused.txt" || fail "refused for another reason"
[ ! -e "$WORK/airgap" ] || fail "a refusal left a directory behind"

step "collect $VERSION for $PLATFORM ${IMAGES}"
collect --accept-licence certifi ${IMAGES:+"$IMAGES"} | tee "$WORK/collected.txt"
DIGEST=$(sed -n 's/^airgap-release-manifest.json sha256 //p' "$WORK/collected.txt")
[ ${#DIGEST} -eq 64 ] || fail "no manifest digest was printed"
ls -l "$WORK/airgap"
"$PYTHON" -I -c 'import json, sys
for e in json.load(open(sys.argv[1]))["contents"]:
    print("permissive    " if e["permissive"] else "NOT PERMISSIVE", e["name"], e["version"] if "version" in e else "", "-", e["licence"])' \
  "$WORK/airgap/airgap-collection.json"

# The verifier comes from this checkout, not from the directory it checks.
mkdir "$WORK/trusted"
cp "$HERE"/{verify_airgap_release,release_manifest,build_compose_bundle}.py "$WORK/trusted/"
verify() {
  "$HERE/loopback_only.sh" "$PYTHON" -I "$WORK/trusted/verify_airgap_release.py" \
    --manifest "$WORK/airgap/airgap-release-manifest.json" --dir "$WORK/airgap" \
    --manifest-sha256 "${1:-$DIGEST}"
}
refuses() { # $1 what, $2 expected exit code, $3 expected text, $4 manifest digest
  local rc=0
  verify "${4:-}" > "$WORK/out.txt" 2>&1 || rc=$?
  [ "$rc" -eq "$2" ] || { cat "$WORK/out.txt"; fail "$1: expected exit $2, got $rc"; }
  grep -qF -- "$3" "$WORK/out.txt" || { cat "$WORK/out.txt"; fail "$1: refused for another reason"; }
  echo "refused: $1"
}

step "verify with no network"
verify

step "the check fails closed with no network"
F="$WORK/airgap/requirements.txt"
mv "$F" "$WORK/kept"
refuses "a missing file" 4 "MISSING   requirements.txt"
ln -s "$WORK/kept" "$F"
refuses "a link that leaves the directory" 1 "requirements.txt: not a regular file"
rm "$F"
{ cat "$WORK/kept"; echo "# changed"; } > "$F"
refuses "a changed file" 1 "MISMATCH  requirements.txt"
rm "$F"
mv "$WORK/kept" "$F"
echo x > "$WORK/airgap/stowaway.txt"
refuses "an extra file" 5 "EXTRA     stowaway.txt"
rm "$WORK/airgap/stowaway.txt"
refuses "another manifest" 3 "not the" "$(printf '0%.0s' {1..64})"
verify > /dev/null # whole again

step "install, capture and validate with no network"
mkdir "$WORK/home" "$WORK/cwd"
cat > "$WORK/install.sh" <<'SH'
set -euo pipefail
cd "$W/cwd"
if "$PYTHON" -I -c 'import socket; socket.create_connection(("pypi.org", 443), timeout=5)' 2>/dev/null; then
  echo "the namespace still has network access" >&2; exit 1
fi
"$PYTHON" -m venv "$W/venv"
"$W/venv/bin/python" -m pip install --quiet --disable-pip-version-check --no-index \
  --find-links "$W/airgap" --require-hashes -r "$W/airgap/requirements.txt"
export PATH="$W/venv/bin:$PATH"
pip check
[[ "$(nova --version)" == *"$VERSION"* ]] || { echo "not $VERSION" >&2; exit 1; }
nova --version
nova capture python -c "print('captured with no network')"
CAPSULES=("$NOVAFABRIC_CAPSULE_DIR"/*/)
nova validate "${CAPSULES[0]}"
SH
# env -i inside: loopback_only.sh may go through sudo, which drops the environment.
"$HERE/loopback_only.sh" env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin PYTHON="$PYTHON" VERSION="$VERSION" W="$WORK" \
  HOME="$WORK/home" XDG_CONFIG_HOME="$WORK/home/config" XDG_DATA_HOME="$WORK/home/data" \
  XDG_STATE_HOME="$WORK/home/state" NOVAFABRIC_HOME="$WORK/home/nova" \
  NOVAFABRIC_CAPSULE_DIR="$WORK/capsules" bash "$WORK/install.sh"

if [ -n "$IMAGES" ]; then
  step "load the NovaFabric image and run it with no registry and no network"
  LOADED=1
  docker load -i "$WORK/airgap/novafabric.oci.tar"
  out=$(docker run --rm --pull=never --network none --entrypoint nova "$TAG" --version)
  echo "$out"
  [[ "$out" == *"$VERSION"* ]] || fail "the loaded image is not $VERSION"
  # Whether Compose can use the pinned reference depends on Docker's image store: reported only.
  PINNED=$(sed -n "s|^ *image: \(ghcr.io/mskazemi/novafabric:[^ ]*\)$|\1|p" \
    <(tar -xzOf "$WORK/airgap/novafabric-compose-$VERSION.tar.gz" \
      "novafabric-compose-$VERSION/compose.yaml") | head -n 1)
  if docker image inspect "$PINNED" >/dev/null 2>&1; then
    echo "NOTE: the reference compose.yaml pins resolves after docker load"
  else
    echo "NOTE: the reference compose.yaml pins does NOT resolve after docker load on this image store"
  fi
  docker info --format 'image store: {{.Driver}} {{json .DriverStatus}}'
fi
printf '\nPASS: %s for %s collected, verified and installed with no network\n' "$VERSION" "$PLATFORM"
