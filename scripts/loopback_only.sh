#!/usr/bin/env bash
# Run a command in a network namespace that holds a loopback interface and nothing else,
# so "no outbound traffic" is enforced by the kernel and not by the program under test.
# The command keeps the caller's user id. If no such namespace can be made, nothing runs.
#
#   usage: loopback_only.sh command [args...]
set -euo pipefail
[ "$#" -gt 0 ] || { echo "usage: $0 command [args...]" >&2; exit 64; }
uid=$(id -u)
gid=$(id -g)

# Run inside the new namespace: bring loopback up, then prove nothing else is routable.
# shellcheck disable=SC2016
prepare='ip link set lo up
if ip route get 192.0.2.1 >/dev/null 2>&1; then
  echo "loopback_only: an outside address is still routable; refusing to run" >&2
  exit 97
fi
'

if unshare --user --map-root-user --net ip link set lo up >/dev/null 2>&1; then
  # shellcheck disable=SC2016
  exec unshare --user --map-root-user --net -- bash -euc \
    "$prepare"'echo "loopback_only: isolated with unshare" >&2
exec unshare --user --map-user="$1" --map-group="$2" -- "${@:3}"' \
    loopback_only "$uid" "$gid" "$@"
fi
# A host that restricts unprivileged user namespaces (GitHub's runners): use sudo to make
# the namespace, then drop back to the caller before the command starts.
if ! sudo -n unshare --net true >/dev/null 2>&1; then
  echo "loopback_only: cannot make a network namespace (unshare and sudo -n both failed);" \
    "nothing was run" >&2
  exit 96
fi
# shellcheck disable=SC2016
exec sudo -n unshare --net -- bash -euc \
  "$prepare"'echo "loopback_only: isolated with sudo -n unshare" >&2
exec setpriv --reuid="$1" --regid="$2" --init-groups -- "${@:3}"' \
  loopback_only "$uid" "$gid" "$@"
