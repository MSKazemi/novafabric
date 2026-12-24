# OpenShift-like read-only investigation (SIMULATED, experimental)

**Use this when you want to** see what evidence of an agent's read-only cluster inspection could look
like, and check it offline, without a cluster.

> **SIMULATED.** The cluster, pods, agent, audit log and trace are invented. Nothing here was run on
> or tested against OpenShift or Kubernetes. NovaFabric is not affiliated with, endorsed, certified or
> supported by Red Hat. OpenShift is a trademark of Red Hat, Inc.

```bash
uv run python examples/openshift-like-demo/run.py /tmp/openshift-like-demo
```

The output directory must not exist. No network, account, model or API key is used. The exit code is
0 only when the genuine evidence holds and every altered input is rejected.

## What happens

```mermaid
flowchart LR
    A[SIMULATED agent script] -->|one tools/call| P[nova mcp-proxy]
    P --> S[SIMULATED read-only MCP server]
    P --> C[Run Capsule]
    C --> B[signed Evidence Bundle]
    F[SIMULATED audit log and trace] --> D[signed audit statement]
    C --> R[tool-call binding report]
    D --> R
    B --> V[nova verify --public-key]
```

## What to look at in the output directory

| File | What it is |
|---|---|
| `report.json` | The verdicts below, labelled `SIMULATED`, and what is not covered |
| `evidence-genuine.zip` | Verifies against `keys/`'s public key (exit 0) |
| `evidence-tampered.zip` | A pod status edited after signing (exit 1) |
| `evidence-resigned.zip` | The status edited, then signed with another key (exit 1: not the trusted signer) |
| `audit-statement.json` | Signed statement over the audit log and trace in `sources/` |

Check a bundle yourself, offline:

```bash
uv run nova verify --public-key /tmp/openshift-like-demo/keys/ed25519.pub.pem /tmp/openshift-like-demo/evidence-genuine.zip
```

The private keys are deleted at the end of the run. The public key is made by the run, so a pass shows
that the files agree with each other, not who produced them. A real reviewer needs a key obtained
from the signer by another route.

## Who provides what

| Part | From |
|---|---|
| Capture of the MCP `tools/call`, Run Capsule, signed Evidence Bundle, offline verification | NovaFabric (`nova capture`, `mcp-proxy`, `export-evidence`, `verify`) |
| Audit statement and tool-call binding | NovaFabric, [experimental Python API](../../docs/ops/k8s-tool-call-binding.md) |
| Audit event format (`audit.k8s.io/v1`) | Upstream Kubernetes; the events here are invented |
| Cluster, agent, MCP server, audit log, trace | This example, all simulated |
| Red Hat | Nothing: no product, code, data, logo or review |
| Model reasoning, what any vendor assistant does internally, RBAC rules, unlogged requests | Nobody: not recorded |

## Versions

Fixture version 1; MCP protocol `2025-06-18`; `audit.k8s.io/v1`. No OpenShift version has been
tested, so no statement is made about the maturity of any OpenShift feature.

## Limits

- A passing verification does not show that the capture is complete.
- The binding report is unsigned and is not inside the Evidence Bundle.
- `allowed` means only that the (simulated) audit log recorded `allow` for that user.
- Setup effort, event omissions and timings have not been measured against native log export.
