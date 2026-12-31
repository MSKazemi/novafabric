# Capturing calls to a Ray Serve endpoint (experimental)

**Use this when you want to** record what your client saw when it called a model served by Ray
Serve, with no GPU, no API key and no change to the server. The demo also shows the opt-in
[receipts](../../docs/integrations/ray-serve.md) that the server itself can write.

The endpoint here is **synthetic**: a fixed answer from [`synthetic.py`](synthetic.py), not a
language model. Ray is not a NovaFabric dependency.

## Run it in one command

From the root of a checkout of this repository (`demo.py` needs code that the published package
0.128.0 does not have yet):

```bash
pip install . -r examples/ray-serve-capture/requirements.txt
python examples/ray-serve-capture/demo.py --out ./ray-demo
```

[`demo.py`](demo.py) starts the endpoint with two replicas, captures the client, validates the
capsule and replays it in forensic mode, and matches the client's calls to the server's receipts.
Then it sends concurrent requests, crashes a replica and retries, compares latency, and stops the
server. It prints each check and writes `result.json`; the exit code is 1 when a check failed. It
uses loopback only. A published NovaFabric later than 0.128.0 will do as well: what 0.128.0 lacks is
the [join report](../../docs/integrations/ray-serve.md#joining-a-clients-calls-to-receipts).
[`requirements.txt`](requirements.txt) pins Ray (Apache-2.0) for this example only.

[`clean-install.sh`](clean-install.sh) does the same from a wheel built from this checkout, in a
fresh environment and in a network namespace that has only the loopback device (Linux, `uv`, `sudo`).

## What was run, and what was not

**Run for real**, on 2026-12-26: `clean-install.sh` with a wheel built from a fresh checkout (the
wheel still carried version 0.123.0, a number that was never published), Ray Serve 2.61.0 with two replicas, Python 3.12.16, one Linux
VM with 32 virtual CPUs, no network device but loopback. To repeat it from the repository:
`uv run pytest tests/test_example_ray_serve_capture.py -m ray_e2e -n 0 -s`.

What it printed about its checks (the `nova capture` messages are left out):

```text
ok   the endpoint is up
ok   the request that found it up has a receipt
ok   client under nova capture: exit 0
ok   one capsule of the client: 1
ok   one call per scenario, none counted twice: 5
ok   redaction proof
ok   nova validate: exit 0
ok   nova replay --mode forensic: exit 0
     receipt: success  (handler_return)
     receipt: success  (handler_return)
     receipt: partial cancelled (handler_return)
     receipt: success  (stream_end)
     receipt: partial cancelled (stream_end)
ok   one receipt per request: 5
ok   the full stream ended
ok   the closed stream and the timeout are partial
ok   client calls with a receipt of the same X-Request-ID: 4 of 4
ok   40 requests, 20 at a time: {200: 40}
ok   each has its own receipt: 40
ok   receipts name the replica that answered: {'86s55hg7': 20, 'vvfwnkws': 20}
ok   a replica that dies gives an error: 500
ok   the client's retry with the same id is answered
ok   one receipt: the attempt that answered: ['success']
ok   after the restart, receipts name a new replica
receipts kept during the measurement: 1592 of 3120 requests (a full queue drops them)
ok   the server stopped: exit 0
ok   receipts of the last requests survive a normal stop: 10
ok   no receipt holds the prompt: 0
all checks passed
```

**Run again** on 2026-12-30 with the masker: a wheel built from a fresh clone, installed with
`requirements.txt` into a fresh environment, Ray Serve 2.61.0, Python 3.12, one laptop (AMD Ryzen 5
PRO 4650U, 12 threads, 30 GB, Linux 7.0) that was also doing other work, in an unprivileged network
namespace with only the loopback device. All checks passed, including `the client's capsule holds no
request or response text: 0`. The output above is from before that check existed.

**The join check** (`the join report correlates each of them with one receipt`) is newer than both
runs above, so their output does not have it. It passed, 4 of 4, on 2026-12-30 in a separate short
run from this checkout (editable install, one repeat of 50 requests, same laptop).

**Only against a stand-in:** the other tests in
[`tests/test_example_ray_serve_capture.py`](../../tests/test_example_ray_serve_capture.py) run the
client against a standard-library HTTP server, and the server code against a stubbed `ray` module.
They are what an ordinary test run covers.

**Not run:** a multi-node cluster, KubeRay, a real model, the OpenAI SDK as the client, and sealing
or exporting the capsule.

## Run it step by step

```bash
pip install . "ray[serve]>=2.61"    # from the root of the checkout

# terminal 1: the endpoint, NOT under capture
python examples/ray-serve-capture/server.py

# terminal 2: tell the wire hooks about the local endpoint, then capture the client
python examples/ray-serve-capture/registry.py ./ray-demo-registry.yaml
export NOVAFABRIC_URL_REGISTRY="$PWD/ray-demo-registry.yaml"
PYTHONPATH="$PWD/examples/ray-serve-capture" \
  nova capture --masker content_mask:MaskContent --output-dir ./runs -- \
  python examples/ray-serve-capture/client.py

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
- **`nova capture` stores request and response text** in the capsule by default, after the secret
  scan. The demo passes the masker [`content_mask.py`](content_mask.py), so its capsule holds a
  marker in place of message contents and response bodies (experimental, `--masker`); leave the
  option out and the text is stored. Roles, model names, headers, error messages and the request
  digest stay either way. Use synthetic or non-sensitive data. `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records requests only.
- The record is made at the HTTP layer, one per HTTP attempt. An OpenAI SDK client pointed at the
  same URL is recorded by the SDK hook as well, with the HTTP record linked to it as its
  transport, so the call counts once. This example exercises httpx only.
- Forensic replay reads this capsule. A strict mocked replay would refuse it: one of the five
  calls has no response to serve.
- Sealing and signed verification are not part of this demo; see
  [`blackbox_demo/`](../blackbox_demo/).

## Latency

`demo.py` runs [`bench.py`](bench.py) several times in three modes, in a rotated order: no capture,
`nova capture` on the client, and receipts in the replica. It prints the median of the repeats of
p50 and p95 with their range, and how many receipts were kept: expect many to be dropped, see
[the limits](../../docs/integrations/ray-serve.md#cost-and-limits). Requests go one at a time to a
synthetic endpoint, so the figures are not model latency or throughput, and they hold for that
machine only. The page above has the figures of an earlier run of the receipts.

After the table it prints the requests per second of each mode, and for the receipts on disk their
size, their delay (from the end of a request to its manifest, on one machine's clock), directories
left unfinished, and request ids with more than one receipt. These lines were added after the runs
described above and have not yet run against a real Ray Serve.

From the run of 2026-12-26 described above, 500 requests per repeat:

| Mode | Repeats | p50 ms | p95 ms | p50 against no capture |
|---|---|---|---|---|
| no capture | 6 | 10.45 (10.40 to 10.68) | 12.10 (12.03 to 12.37) |  |
| nova capture on the client | 6 | 10.90 (10.63 to 10.95) | 12.45 (12.17 to 12.53) | +0.45 ms (+4%) |
| receipts in the replica | 6 | 11.38 (11.31 to 11.53) | 17.15 (16.94 to 17.51) | +0.93 ms (+9%) |

From the run of 2026-12-30 on the laptop, 500 requests per repeat, client captured with the masker:

| Mode | Repeats | p50 ms | p95 ms | p50 against no capture |
|---|---|---|---|---|
| no capture | 6 | 12.56 (11.77 to 13.11) | 13.97 (13.39 to 14.23) |  |
| nova capture on the client | 6 | 13.79 (12.30 to 14.18) | 15.20 (14.77 to 20.01) | +1.23 ms (+10%) |
| receipts in the replica | 6 | 14.83 (14.30 to 17.38) | 27.39 (26.07 to 55.28) | +2.26 ms (+18%) |

The laptop was not idle, so compare the modes within a run and not the two machines.
