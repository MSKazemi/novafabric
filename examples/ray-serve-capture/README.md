# Capturing calls to a Ray Serve endpoint (experimental)

**Use this when you want to** record what your client saw when it called a model served by Ray
Serve, with no GPU, no API key and no change to the server. The demo also shows the opt-in
[receipts](../../docs/integrations/ray-serve.md) that the server itself can write.

The endpoint here is **synthetic**: a fixed answer from [`synthetic.py`](synthetic.py), not a
language model. Ray is not a NovaFabric dependency.

## Run it in one command

```bash
pip install novafabric "ray[serve]==2.61.0"
python examples/ray-serve-capture/demo.py --out ./ray-demo
```

[`demo.py`](demo.py) starts the endpoint with two replicas, captures the client, validates the
capsule and replays it in forensic mode, and matches the client's calls to the server's receipts.
Then it sends concurrent requests, crashes a replica and retries, compares latency, and stops the
server. It prints each check and writes `result.json`; the exit code is 1 when a check failed. It
uses loopback only. It needs NovaFabric 0.124.0 or later. It passed once, on 2026-12-24, against Ray
Serve 2.61.0 on one Linux machine (Python 3.12); the receipts' handling of streams was changed after that.

[`clean-install.sh`](clean-install.sh) does the same from a wheel built from this checkout, in a
fresh environment and in a network namespace that has only the loopback device (Linux, `uv`, `sudo`).

## Run it step by step

```bash
pip install novafabric "ray[serve]>=2.61"

# terminal 1: the endpoint, NOT under capture
python examples/ray-serve-capture/server.py

# terminal 2: tell the wire hooks about the local endpoint, then capture the client
python examples/ray-serve-capture/registry.py ./ray-demo-registry.yaml
export NOVAFABRIC_URL_REGISTRY="$PWD/ray-demo-registry.yaml"
nova capture --output-dir ./runs -- python examples/ray-serve-capture/client.py

nova validate ./runs/<run-id>
nova replay ./runs/<run-id> --mode forensic     # reads the capsule, executes nothing
```

The registry file keeps every default provider pattern and adds one for
`http://127.0.0.1:8100/v1/` (and `/receipts/v1/`). If you change the port, pass `--port` to `server.py` and
`registry.py`, and `--base-url` to `client.py`.

## What the capsule should hold

| Client scenario | Expected record in `model-calls.jsonl` |
|---|---|
| success | one record, status `success` |
| error (HTTP 500) | one record, status `error` |
| timeout | one record, status `error`, no response |
| stream | one record, written when the stream is read to its end |
| cancelled stream | one record, response marked incomplete |

## Limits

- **The client's capsule is client-observed only.** It has nothing from inside Ray: not the proxy,
  the replica, retries, autoscaling or which replica answered. A record is not proof of what the
  server executed. With `server.py --receipts DIR` the replica writes metadata-only receipts too;
  they can be dropped or lost, and the shared `X-Request-ID` is a correlation, not proof.
- **Request and response text is stored** in the capsule, after the secret scan. Use synthetic or
  non-sensitive data. `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records requests only.
- The record is made at the HTTP layer, one per HTTP attempt. An OpenAI SDK client pointed at the
  same URL is recorded by the SDK hook as well, with the HTTP record linked to it as its
  transport, so the call counts once. This example exercises httpx only.
- Sealing and signed verification are not part of this demo; see
  [`blackbox_demo/`](../blackbox_demo/).

## Latency

`demo.py` runs [`bench.py`](bench.py) several times in three modes, in a rotated order: no capture,
`nova capture` on the client, and receipts in the replica. It prints the median of the repeats of
p50 and p95 with their range, and how many receipts were kept: expect many to be dropped, see
[the limits](../../docs/integrations/ray-serve.md#cost-and-limits). Requests go one at a time to a
synthetic endpoint, so the figures are not model latency or throughput, and they hold for that
machine only. No figures are published here.
