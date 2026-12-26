#!/usr/bin/env bash
# demo.py from an installed wheel, without a network (Linux; needs uv, and sudo for the empty
# network namespace). Usage: clean-install.sh <new results folder> [options of demo.py]
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: $0 <new results folder> [options of demo.py]"; exit 2; }
out=$(realpath -m "$1"); shift
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT

uv build -q --wheel --out-dir "$work/dist" "$here/../.."
uv venv -q --python 3.12 "$work/venv"
uv pip install -q --python "$work/venv/bin/python" "$work"/dist/*.whl -r "$here/requirements.txt"
cp -r "$here" "$work/demo"  # away from the checkout, so only the wheel can be imported
cd "$work"

# Only the loopback device exists in the new namespace: no request can leave the machine.
sudo unshare --net -- bash -c '
  ip link set lo up; echo "network devices:"; ip -brief link; exec sudo -u "$0" -- "$@"
' "$(id -un)" env -u PYTHONPATH "$work/venv/bin/python" "$work/demo/demo.py" --out "$out" "$@"
