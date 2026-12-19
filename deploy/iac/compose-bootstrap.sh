#!/usr/bin/env bash
# EXPERIMENTAL: start one pinned NovaFabric Compose release bundle on a host
# created by a deploy/iac example, with Docker's state and the bundle's data on
# the dedicated data volume. Tested only against stand-ins for docker, systemctl
# and apt-get; this project has not run it on any VM.
#
# usage: sudo ./compose-bootstrap.sh novafabric-compose-X.Y.Z.tar.gz SHA256
#
# SHA256 is the digest of the bundle you verified (cosign) on your workstation.
# Rerunning with the same bundle is safe: .env and the data are kept. Upgrading
# to another version is not done here; follow "Upgrade" in the bundle README.
set -euo pipefail

STATE_DIR="${NOVA_STATE_DIR:-/var/lib/novafabric}"
ETC_DIR="${NOVA_ETC_DIR:-/etc}"
unset NOVA_DATA_DIR # .env decides it, for this run and every later one

die() {
  echo "compose-bootstrap: $*" >&2
  exit 1
}

[ "$#" -eq 2 ] || die "usage: compose-bootstrap.sh novafabric-compose-X.Y.Z.tar.gz SHA256"
bundle=$1
digest=$2
name=$(basename "$bundle")
[[ $name =~ ^novafabric-compose-[0-9]+\.[0-9]+\.[0-9]+\.tar\.gz$ ]] ||
  die "not a release bundle name: $name"
[[ $digest =~ ^[0-9a-f]{64}$ ]] || die "SHA256 must be 64 lowercase hex characters"
[ "$(id -u)" = 0 ] || die "run as root"
[ -f "$bundle" ] || die "no such file: $bundle"
echo "$digest  $bundle" | sha256sum --check --status || die "SHA-256 of $name does not match"
mountpoint -q "$STATE_DIR" || die "$STATE_DIR is not a mount point: refusing to use the boot disk"

release=${name%.tar.gz}
compose_dir="$STATE_DIR/compose"
for other in "$compose_dir"/novafabric-compose-*; do
  if [ -f "$other/.env" ] && [ "$(basename "$other")" != "$release" ]; then
    die "$(basename "$other") is installed; follow \"Upgrade\" in the bundle README"
  fi
done

daemon_json="$ETC_DIR/docker/daemon.json"
wanted="{\"data-root\": \"$STATE_DIR/docker\"}"
if [ -e "$daemon_json" ] && [ "$(cat "$daemon_json")" != "$wanted" ]; then
  die "$daemon_json exists with other settings; set data-root there yourself"
fi

# The host-installed server from the first boot must not share the data volume.
if systemctl cat novafabric.service >/dev/null 2>&1; then
  systemctl disable --now novafabric
fi

# Configure Docker before installing it, so no volume lands on the boot disk.
install -d "$ETC_DIR/docker" "$ETC_DIR/systemd/system/docker.service.d"
echo "$wanted" >"$daemon_json"
printf '[Unit]\nRequiresMountsFor=%s\n' "$STATE_DIR" \
  >"$ETC_DIR/systemd/system/docker.service.d/data-disk.conf"
apt-get update
apt-get install -y docker.io docker-compose-v2
systemctl daemon-reload
systemctl restart docker
[ "$(docker info --format '{{.DockerRootDir}}')" = "$STATE_DIR/docker" ] ||
  die "Docker does not use $STATE_DIR/docker"

install -d -m 0700 "$compose_dir"
tar -xzf "$bundle" -C "$compose_dir"
cd "$compose_dir/$release"
sha256sum --check --quiet SHA256SUMS || die "bundle files do not match SHA256SUMS"

data_dir="$compose_dir/data"
if [ ! -e .env ]; then
  (
    umask 077
    python3 -c 'import secrets, sys
print("NOVA_POSTGRES_PASSWORD=" + secrets.token_hex(32))
print("NOVA_DATA_DIR=" + sys.argv[1])' "$data_dir" >.env.new
    mv .env.new .env
  )
fi
mkdir -p "$data_dir/capsules" "$data_dir/nova"
chown -R 1000:1000 "$data_dir" # the container user

# The preflight's port check fails once the stack holds the port.
if [ -z "$(docker compose ps -q)" ]; then
  python3 compose_preflight.py --compose-file compose.yaml
fi
docker compose config --quiet
docker compose pull
docker compose up -d --wait
echo "compose-bootstrap: $release is up; the dashboard listens on 127.0.0.1:4321"
