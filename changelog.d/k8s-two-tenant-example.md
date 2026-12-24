---
section: Added
---

- **An example that binds two tenants' tool calls to a real Kubernetes audit log (experimental).**
  `scripts/k8s_binding_kind_smoke.sh` starts a throwaway kind cluster, makes MCP tool calls with two
  tenants' service accounts, then swaps evidence between the tenants offline and expects no swapped call to be
  `allowed`. A small program checks a statement without NovaFabric. The guide now lists each
  [threat and what stops it](docs/ops/k8s-tool-call-binding.md#threats), including what is not detected. Tested
  against a stand-in API server; no run on a real cluster has been recorded yet.
