#!/usr/bin/env bash
# Write one golden Evidence Bundle with a RELEASED novafabric wheel from PyPI.
#
#   scripts/gen_golden_bundle.sh 0.122.0 --timestamp --with-custody
#
# Extra arguments go to `nova export-evidence`. With --timestamp, a throwaway RFC 3161
# authority on loopback signs the token. The capsule is the committed golden capsule
# (synthetic data). No private key leaves the work directory, which is deleted on exit.
# Needs uv, OpenSSL 3, curl, jq and network access to PyPI.
set -euo pipefail

version=${1:?usage: gen_golden_bundle.sh <released version> [export options]}
shift
repo=$(cd "$(dirname "$0")/.." && pwd)
source_capsule=tests/fixtures/golden-capsule/v0.109.0-evidence-lab
out=$repo/tests/fixtures/golden-bundle/v$version
[ ! -e "$out" ] || { echo "$out exists: a golden fixture is never rewritten" >&2; exit 1; }

work=$(mktemp -d)
server=
cleanup() {
    [ -z "$server" ] || kill "$server" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT
mkdir "$work/home"
clean() { env -i PATH="$PATH" HOME="$work/home" NOVAFABRIC_HOME="$work/home/nf" "$@"; }

read -r url digest < <(curl -fsS "https://pypi.org/pypi/novafabric/$version/json" |
    jq -r '.urls[] | select(.packagetype == "bdist_wheel") | "\(.url) \(.digests.sha256)"')
wheel=$work/$(basename "$url")
curl -fsS -o "$wheel" "$url"
echo "$digest  $wheel" | sha256sum --check --quiet
clean uv venv -q --python 3.12 "$work/venv"
clean uv pip install -q --python "$work/venv/bin/python" "$wheel"

cp -r "$repo/$source_capsule/corrected" "$work/capsule"
for empty in $(jq -r '.empty_dirs[]? | select(startswith("corrected/")) | ltrimstr("corrected/")' \
    "$repo/$source_capsule/MANIFEST.json"); do
    mkdir -p "$work/capsule/$empty"
done
openssl genpkey -algorithm ed25519 -out "$work/signer.pem"

options=("$@")
timestamped=
for option in "$@"; do [ "$option" != --timestamp ] || timestamped=1; done
if [ -n "$timestamped" ]; then
    cd "$work"
    openssl req -x509 -newkey rsa:2048 -nodes -days 36500 -subj "/CN=golden fixture TSA CA" \
        -keyout tsa-ca.key -out tsa-ca.crt 2>/dev/null
    openssl req -newkey rsa:2048 -nodes -subj "/CN=golden fixture TSA" \
        -keyout tsa.key -out tsa.csr 2>/dev/null
    printf 'extendedKeyUsage=critical,timeStamping\nkeyUsage=critical,digitalSignature\n' >tsa.ext
    openssl x509 -req -in tsa.csr -CA tsa-ca.crt -CAkey tsa-ca.key -set_serial 2 -days 36500 \
        -extfile tsa.ext -out tsa.crt 2>/dev/null
    cat >tsa.cnf <<CNF
[tsa]
default_tsa = golden
[golden]
serial = $work/tsa.serial
signer_cert = $work/tsa.crt
signer_key = $work/tsa.key
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256, sha384, sha512
ess_cert_id_alg = sha256
CNF
    echo 01 >tsa.serial
    cat >tsa.py <<'PY'
import http.server, pathlib, subprocess, sys

class Reply(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        pathlib.Path("request.tsq").write_bytes(self.rfile.read(int(self.headers["Content-Length"])))
        subprocess.run(["openssl", "ts", "-reply", "-config", "tsa.cnf", "-queryfile",
                        "request.tsq", "-out", "reply.tsr"], check=True, capture_output=True)
        body = pathlib.Path("reply.tsr").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/timestamp-reply")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

server = http.server.HTTPServer(("127.0.0.1", 0), Reply)
pathlib.Path("port").write_text(str(server.server_port))
server.serve_forever()
PY
    python3 -I tsa.py &
    server=$!
    until [ -s port ]; do sleep 0.2; done
    options+=(--timestamp-url "http://127.0.0.1:$(cat port)/")
fi

mkdir -p "$work/out"
cd "$work"
clean "$work/venv/bin/nova" export-evidence "$work/capsule" --key "$work/signer.pem" \
    --output "$work/out/bundle.zip" ${options[@]+"${options[@]}"}
openssl pkey -in "$work/signer.pem" -pubout -out "$work/out/signer.pub"
[ -z "$timestamped" ] || cp "$work/tsa-ca.crt" "$work/out/tsa-ca.cer"

# Refuse a bundle that carries this machine's paths, user or host name.
mkdir "$work/unpacked"
unzip -qq "$work/out/bundle.zip" -d "$work/unpacked"
for private in "$HOME" "$work" "$(id -un)" "$(hostname)" 'PRIVATE KEY'; do
    if grep -rqF -- "$private" "$work/unpacked"; then
        echo "the bundle holds $private; not written" >&2
        exit 1
    fi
done

jq -n --arg version "$version" --arg wheel "$(basename "$wheel")" --arg wheel_sha256 "$digest" \
    --arg capsule "$source_capsule/corrected" --arg options "$*" \
    --arg bundle "$(sha256sum "$work/out/bundle.zip" | cut -d' ' -f1)" \
    --arg openssl "$(openssl version)" --arg python "$("$work/venv/bin/python" -V)" \
    '{about: "test fixture, not a NovaFabric portable format",
      generator: "scripts/gen_golden_bundle.sh", novafabric_version: $version,
      wheel: $wheel, wheel_sha256: $wheel_sha256, source_capsule: $capsule,
      export_options: $options, bundle_sha256: $bundle, openssl: $openssl, python: $python}' \
    >"$work/out/MANIFEST.json"

mkdir -p "$(dirname "$out")"
cp -r "$work/out" "$out"
echo "wrote $out"
