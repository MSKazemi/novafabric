# Capturing calls to a Ray Serve endpoint (experimental)

**Use this when you want to** record what your client saw when it called a model served by Ray
Serve, with no GPU, no API key and no change to the server.

The endpoint here is **synthetic**: a fixed answer from [`synthetic.py`](synthetic.py), not a
language model. Ray is not a NovaFabric dependency.

## Run it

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
`http://127.0.0.1:8100/v1/`. If you change the port, pass `--port` to `server.py` and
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

- **Client-observed only.** Nothing inside Ray is recorded: not the proxy, the replica, retries,
  autoscaling or which replica answered. A record is not proof of what the server executed.
- **Request and response text is stored** in the capsule, after the secret scan. Use synthetic or
  non-sensitive data. `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records requests only.
- The record is made at the HTTP layer, one per HTTP attempt. An OpenAI SDK client pointed at the
  same URL is recorded by the SDK hook as well, with the HTTP record linked to it as its
  transport, so the call counts once. This example exercises httpx only.
- Sealing and signed verification are not part of this demo; see
  [`blackbox_demo/`](../blackbox_demo/).

## Latency

[`bench.py`](bench.py) prints p50/p95 and machine facts. Run it with and without `nova capture`
on one machine. No figures are published here.
