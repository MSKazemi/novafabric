# Partial evidence hand-over (SYNTHETIC, experimental)

**Use this when you want to** see how a reviewer checks evidence of some runs, offline, and learns
which runs in scope were left out.

> **SYNTHETIC.** The runs, the exporter and the authority are invented. No network, account, model
> or API key is used.

```bash
uv run python examples/evidence-handover/run.py /tmp/evidence-handover
```

The output directory must not exist. The exit code is 0 only when the hand-over verifies as partial
and both wrong inputs are rejected.

## What happens

1. The exporter captures three small runs and lists all three in `runs-in-scope.txt`.
2. `nova evidence export-selection` signs one Evidence Bundle that holds two of them. It names the
   third as left out, and records who exports and under which authority.
3. The reviewer has another folder, an empty NovaFabric home, the ZIP and the exporter's public key.
   `nova verify` runs there three times.

| Reviewed | Result |
|---|---|
| `reviewer/handover.zip` with `exporter.pub.pem` | Exit 0; 3 listed, 2 held, 1 left out |
| `reviewer/altered.zip`, which claims that nothing was left out | Exit 1 |
| `reviewer/handover.zip` with another signer's public key | Exit 1 |

`report.json` holds the three results and what they do not cover. Check the bundle yourself:

```bash
uv run nova verify /tmp/evidence-handover/reviewer/handover.zip --public-key /tmp/evidence-handover/reviewer/exporter.pub.pem
```

## Limits

- The exporter wrote the list. Nothing shows that it holds every run that happened.
- The exporter and the authority are "stated by the exporter, not checked".
- The script makes the key and deletes the private half. A real reviewer needs the public key from
  the signer by another route.
- The reviewer sees the ID of the run that was left out.

Reference:
[`nova evidence export-selection`](../../docs/cli-reference.md#nova-evidence-export-selection-experimental).
