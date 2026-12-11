#!/usr/bin/env bash
# Smoke-test the OCB distribution built from ocb/builder-config.yaml.
#
# Run it from collector/ after `builder --config ocb/builder-config.yaml`. The
# Build Artifacts job of .github/workflows/collector-ci.yml runs it the same way.
#
# It checks that `components` lists novaseal_batch_signer, then validates and
# starts a minimal otlp -> debug logs pipeline and reads otelcol_* internal
# metrics from its Prometheus endpoint. Both ports are configurable, so the
# smoke test can run on a machine where something else holds the defaults:
#
#   OCB_BIN                  binary to test (default ./ocb/build/novafabric-collector-ocb)
#   OCB_SMOKE_METRICS_PORT   internal metrics port on 127.0.0.1 (default 8888)
#   OCB_SMOKE_OTLP_PORT      OTLP gRPC receiver port on 127.0.0.1 (default 44317)
#   OCB_SMOKE_PORT_WAIT      seconds to wait for a busy port to be freed (default 10)
#   OCB_SMOKE_START_TIMEOUT  seconds to wait for the metrics endpoint (default 30)
#
# A port that is still in use after OCB_SMOKE_PORT_WAIT fails the run before
# the collector starts: otherwise the collector cannot bind it, or the metrics
# check reads a different process that happens to serve /metrics there.
#
# Exit codes: 0 pass, 1 smoke check failed, 2 bad setting or port busy.
set -euo pipefail

BIN=${OCB_BIN:-./ocb/build/novafabric-collector-ocb}
METRICS_PORT=${OCB_SMOKE_METRICS_PORT:-8888}
OTLP_PORT=${OCB_SMOKE_OTLP_PORT:-44317}
PORT_WAIT=${OCB_SMOKE_PORT_WAIT:-10}
START_TIMEOUT=${OCB_SMOKE_START_TIMEOUT:-30}

die() {
	local code=$1
	shift
	echo "ocb-smoke: $*" >&2
	exit "$code"
}

is_uint() { [[ $1 =~ ^[0-9]+$ ]]; }

for setting in METRICS_PORT OTLP_PORT; do
	value=${!setting}
	if ! is_uint "$value" || ((10#$value < 1 || 10#$value > 65535)); then
		die 2 "OCB_SMOKE_${setting}=$value is not a TCP port (1-65535)"
	fi
done
[[ $METRICS_PORT != "$OTLP_PORT" ]] ||
	die 2 "OCB_SMOKE_METRICS_PORT and OCB_SMOKE_OTLP_PORT are both $METRICS_PORT; they must differ"
is_uint "$PORT_WAIT" || die 2 "OCB_SMOKE_PORT_WAIT=$PORT_WAIT is not a whole number of seconds"
is_uint "$START_TIMEOUT" || die 2 "OCB_SMOKE_START_TIMEOUT=$START_TIMEOUT is not a whole number of seconds"
[[ -x $BIN ]] || die 2 "$BIN is not an executable; build it first: builder --config ocb/builder-config.yaml"

# A port is busy when a TCP connect to it on 127.0.0.1 succeeds.
port_busy() {
	timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$1" 2>/dev/null
}

# Wait up to PORT_WAIT seconds for a port to be free, then fail with the
# variable that moves it.
wait_port_free() {
	local port=$1 var=$2 waited=0
	while port_busy "$port"; do
		if ((waited >= PORT_WAIT)); then
			die 2 "port $port on 127.0.0.1 is in use (still busy after ${PORT_WAIT}s); stop what holds it or set $var to a free port"
		fi
		((waited == 0)) && echo "ocb-smoke: port $port is in use; waiting up to ${PORT_WAIT}s for it to be freed" >&2
		sleep 1
		waited=$((waited + 1))
	done
}

wait_port_free "$METRICS_PORT" OCB_SMOKE_METRICS_PORT
wait_port_free "$OTLP_PORT" OCB_SMOKE_OTLP_PORT

WORK=$(mktemp -d)
PID=
cleanup() {
	if [[ -n $PID ]]; then
		kill "$PID" 2>/dev/null || true
		wait "$PID" 2>/dev/null || true
	fi
	rm -rf "$WORK"
}
trap cleanup EXIT

"$BIN" components >"$WORK/components.txt"
grep -q 'name: novaseal_batch_signer' "$WORK/components.txt" || {
	cat "$WORK/components.txt"
	die 1 "novaseal_batch_signer missing from the OCB build"
}

# The metrics reader repeats the upstream default (a Prometheus pull reader),
# with the port from OCB_SMOKE_METRICS_PORT and an explicit IPv4 loopback host.
printf '%s\n' \
	"receivers: {otlp: {protocols: {grpc: {endpoint: \"127.0.0.1:${OTLP_PORT}\"}}}}" \
	'exporters: {debug: {}}' \
	'service:' \
	"  telemetry: {metrics: {readers: [{pull: {exporter: {prometheus: {host: \"127.0.0.1\", port: ${METRICS_PORT}}}}}]}}" \
	'  pipelines: {logs: {receivers: [otlp], exporters: [debug]}}' \
	>"$WORK/smoke.yaml"
"$BIN" validate --config "$WORK/smoke.yaml"

"$BIN" --config "$WORK/smoke.yaml" >"$WORK/run.log" 2>&1 &
PID=$!

ok=0
for _ in $(seq 1 "$START_TIMEOUT"); do
	if ! kill -0 "$PID" 2>/dev/null; then
		cat "$WORK/run.log"
		PID=
		die 1 "the collector exited before serving metrics on 127.0.0.1:${METRICS_PORT} (log above)"
	fi
	# The endpoint can answer before the first otelcol_* series is recorded, so a
	# scrape without them is retried, not taken as the answer.
	if curl -fsS "http://127.0.0.1:${METRICS_PORT}/metrics" -o "$WORK/metrics.txt" 2>/dev/null &&
		grep -q '^otelcol_' "$WORK/metrics.txt"; then
		ok=1
		break
	fi
	sleep 1
done
if [[ $ok != 1 ]]; then
	cat "$WORK/run.log"
	die 1 "no otelcol_* metrics on 127.0.0.1:${METRICS_PORT} within ${START_TIMEOUT}s"
fi
echo "OK: OCB build lists novaseal_batch_signer and serves internal metrics on 127.0.0.1:${METRICS_PORT} (OTLP gRPC on ${OTLP_PORT})"
