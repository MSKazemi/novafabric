#!/usr/bin/env bash
# Second-run idempotence check for the single-host Ansible role (#235).
#
# Status: EXPERIMENTAL. On 2026-12-18 the recap and preservation checks passed on test VMs
# (Ubuntu 24.04 and Debian 13) installing 0.111.0, and on GitHub Actions installing 0.114.0;
# the current default has not been run.
#
# Starts a systemd-capable container, applies deploy/ansible/site.yml to it twice,
# and fails unless the PLAY RECAP of the SECOND run reports changed=0 and failed=0
# (and unreachable=0) for every host. It then fails unless the second run also kept
# what an operator cares about: a marker file planted in the data home, the token the
# server generated on first start, the secrets file, and the service's main PID (a
# restart would give a new one); and unless /readyz still answers. Container-specific
# settings are passed with --extra-vars on the command line; the role itself is not
# modified. Paths below are the role's defaults.
#
# Usage: deploy/ansible/ci/idempotence.sh            (needs docker, uv on PATH)
#   NOVAFABRIC_VERSION  release to install (default 0.117.0)
#   ANSIBLE_CORE        ansible-core pin (default 2.22.0)
#   IDEMPOTENCE_IMAGE   systemd-capable base image (default jrei/systemd-ubuntu:24.04)
#   KEEP_CONTAINER=1    leave the container running for debugging
set -euo pipefail

version="${NOVAFABRIC_VERSION:-0.117.0}"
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

# snapshot_state -> key=value lines, run in the container. Fails (nonzero) when a file is
# missing, so a missing token never compares equal to a missing token.
snapshot_state() {
  docker exec "$name" bash -c '
    set -eo pipefail
    echo "server_token=$(sha256sum /var/lib/novafabric/home/.server-token | cut -d" " -f1)"
    echo "secrets_env=$(sha256sum /etc/novafabric/secrets.env | cut -d" " -f1)"
    echo "marker=$(sha256sum /var/lib/novafabric/home/idempotence-marker | cut -d" " -f1)"
    echo "main_pid=$(systemctl show --property MainPID --value novafabric.service)"
  '
}

# compare_state BEFORE AFTER -> exit 0 only when both snapshots carry a value for every
# key (two equally empty snapshots prove nothing) and are identical. Prints the diff.
compare_state() {
  local key
  for key in server_token secrets_env marker; do
    grep -Eq "^${key}=[0-9a-f]{64}$" "$1" || { echo "snapshot lacks a value for ${key}" >&2; return 1; }
  done
  # MainPID is 0 when the unit is not running
  grep -Eq '^main_pid=[1-9][0-9]*$' "$1" || { echo "snapshot lacks a value for main_pid" >&2; return 1; }
  diff -u "$1" "$2" >&2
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
docker exec "$name" bash -c \
  "echo keep-$$ >/var/lib/novafabric/home/idempotence-marker && chown novafabric:novafabric /var/lib/novafabric/home/idempotence-marker"
snapshot_state >"$workdir/state1.txt"
echo "== run 2: must change nothing"
run_play | tee "$workdir/run2.log"
snapshot_state >"$workdir/state2.txt"

if parse_recap "$workdir/run2.log"; then
  echo "idempotent: second run reported changed=0 failed=0"
else
  echo "NOT idempotent: second run did not report changed=0 failed=0" >&2
  sed -n '/^PLAY RECAP/,$p' "$workdir/run2.log" >&2
  exit 1
fi

if compare_state "$workdir/state1.txt" "$workdir/state2.txt"; then
  echo "preserved: marker, server token, secrets file and service PID unchanged"
else
  echo "NOT preserved: the second run changed state it must keep" >&2
  exit 1
fi
docker exec "$name" curl -fsS --max-time 10 http://127.0.0.1:7433/readyz >/dev/null
echo "ready: /readyz answers after the second run"
# name what was actually installed, so a passing log says which release it proves
installed="$(docker exec "$name" /opt/novafabric/venv/bin/python -c \
  "import importlib.metadata as m; print(m.version('novafabric'))")"
[ "$installed" = "$version" ] || { echo "installed novafabric ${installed}, expected ${version}" >&2; exit 1; }
echo "installed: novafabric ${installed}"
