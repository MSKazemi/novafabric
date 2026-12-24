# Two tenants, one Kubernetes audit log (experimental)

**Use this when you want to** see which MCP tool calls of two tenants can be bound to a real API
server's audit log, and what happens when evidence of the tenants is mixed up.

```bash
uv sync --all-extras --frozen
NOVA_BINDING_OUT=/tmp/two-tenants scripts/k8s_binding_kind_smoke.sh
```

It needs Docker, [kind](https://kind.sigs.k8s.io/) v0.33.0 and `kubectl`, creates a throwaway cluster
and always deletes it. **Status:** the tests use a stand-in API server. The whole script passed on
2026-12-24 on one kind cluster with Kubernetes 1.37.0; no other cluster was tried.

## What happens

1. A kind cluster starts with an audit log. `tenants.yaml` creates two namespaces. Each identity may
   list the ConfigMaps of one namespace: no ClusterRole, no wildcard, no Secrets, no pod.
2. A scripted agent makes six tool calls through `nova capture` and `nova mcp-proxy`. `mcp_server.py` asks the
   API server with a service account token of ten minutes and writes a trace with the `Audit-ID` of each answer.
3. Without a network, `run.py check` signs one audit statement per case, binds the calls and
   swaps evidence. `check_statement.py` checks one statement again without NovaFabric.

## The cases

| Case | Expected | Why |
|---|---|---|
| `a-own`, `b-own` | `allowed` | Each tenant's call, with its own statement out of one shared log |
| `a-reads-b` | `unknown` | RBAC refused it; tenant A's statement does not show tenant B's namespace |
| `a-reads-b-operator` | `denied` | The same call with an operator's statement over both namespaces |
| `visitor` | `unknown` | The API server allowed an identity of tenant B; `expected_user` tells it apart |
| `bad-token` | `denied` | 401, no user |
| `reused-audit-id` | `unknown` | Tenant B sent the audit ID of tenant A's request: the statement is `INVALID` |
| `statement-of-b`, `trace-of-b`, `another-audit-log` | `unknown` | Wrong signer, or not the file that was signed |
| `statement-of-b-signed-by-a` | `unknown` | Rightly signed, but it holds nothing of this call |
| `audit-id-of-b`, `audit-id-of-b-own-scope` | `unknown` | Tenant A's trace names tenant B's request |

The run also fails if a bearer token is in any file it left, or if tenant A's files hold the name
of tenant B's ConfigMap.

## Limits

- The agent is a script and the MCP server is written for this example, not a vendor's.
- Kubernetes only. OpenShift, its Security Context Constraints and Routes are not used.
- Every identity is a service account. Users of an OIDC issuer are not tested on a cluster.
- The keys are made by the run, so a pass shows that the files agree, not who signed them.
- See [what the binding does not cover](../../docs/ops/k8s-tool-call-binding.md#threats).
