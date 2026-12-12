#!/usr/bin/env bash
# Second-run idempotence check for the single-host Ansible role (#235).
#
# Status: EXPERIMENTAL, written but never run in CI at the time of writing.
#
# Starts a systemd-capable container, applies deploy/ansible/site.yml to it twice,
# and fails unless the PLAY RECAP of the SECOND run reports changed=0 and failed=0
# (and unreachable=0) for every host. Container-specific settings are passed with
# --extra-vars on the command line; the role itself is not modified.
#
# Usage: deploy/ansible/ci/idempotence.sh            (needs docker, uv on PATH)
#   NOVAFABRIC_VERSION  release to install (default 0.111.0)
#   ANSIBLE_CORE        ansible-core pin (default 2.22.0)
#   IDEMPOTENCE_IMAGE   systemd-capable base image (default jrei/systemd-ubuntu:24.04)
#   KEEP_CONTAINER=1    leave the container running for debugging
set -euo pipefail

version="${NOVAFABRIC_VERSION:-0.111.0}"
ansible_core="${ANSIBLE_CORE:-2.22.0}"
image="${IDEMPOTENCE_IMAGE:-jrei/systemd-ubuntu:24.04}"
name="nova-ansible-idem-$$"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
workdir="$(mktemp -d)"

cleanup() {
  rm -rf "$workdir"
  if [ "${KEEP_CONTAINER:-0}" != "1" ]; then
    docker rm -f "$name" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

# parse_recap FILE -> exit 0 only when every host line of the recap has changed=0,
# failed=0 and unreachable=0, and at least one host line exists.
parse_recap() {
  awk '
    /^PLAY RECAP/ { in_recap = 1; next }
    in_recap && /changed=[0-9]+/ {
      hosts++
      if ($0 !~ /changed=0( |$)/ || $0 !~ /failed=0( |$)/ || $0 !~ /unreachable=0( |$)/) bad++
    }
    END { exit (hosts > 0 && bad == 0) ? 0 : 1 }
  ' "$1"
}

docker run -d --name "$name" --privileged --cgroupns=host \
  -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock \
  "$image" >/dev/null
# apt's signature check ran into systemd still booting (a "GPG error ... not signed" on a fresh
# container, intermittent): wait for the init to settle, then retry the install once.
docker exec "$name" systemctl is-system-running --wait >/dev/null 2>&1 || true
apt_setup='apt-get update -qq && apt-get install -y -qq python3 python3-venv sudo acl curl ca-certificates >/dev/null'
docker exec "$name" bash -c "$apt_setup" || {
  echo "apt setup failed once; retrying after 10 s"
  sleep 10
  docker exec "$name" bash -c "$apt_setup"
}
docker cp "$(command -v uv)" "$name:/usr/local/bin/uv"
docker cp "$(command -v uvx)" "$name:/usr/local/bin/uvx"
docker cp "$here" "$name:/opt/ansible"

cat >"$workdir/inventory.yml" <<INV
novafabric_servers:
  hosts:
    localhost:
      ansible_connection: local
INV
docker cp "$workdir/inventory.yml" "$name:/opt/ansible/ci-inventory.yml"

run_play() {
  docker exec -w /opt/ansible -e UV_PYTHON=3.13 -e LANG=C.UTF-8 -e LC_ALL=C.UTF-8 "$name" \
    uvx --from "ansible-core==${ansible_core}" ansible-playbook \
      -i ci-inventory.yml site.yml \
      --extra-vars "{\"novafabric_version\": \"${version}\", \"novafabric_backend\": \"sqlite\", \"novafabric_backup_timer_enabled\": false}"
}

echo "== run 1: converge"
run_play | tee "$workdir/run1.log"
echo "== run 2: must change nothing"
run_play | tee "$workdir/run2.log"

if parse_recap "$workdir/run2.log"; then
  echo "idempotent: second run reported changed=0 failed=0"
else
  echo "NOT idempotent: second run did not report changed=0 failed=0" >&2
  sed -n '/^PLAY RECAP/,$p' "$workdir/run2.log" >&2
  exit 1
fi
