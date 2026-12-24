---
section: Added
---

- **Made-up test cases for binding MCP tool calls to Kubernetes audit evidence (experimental, Python
  API).** 17 cases in `tests/fixtures/mcp_k8s_correlation/cases.json` cover a read that never reaches
  the API server, tool errors, refusals that the tool reports as a success, a revoked token, delegation
  to another user, and missing, empty or mismatched audit IDs and trace contexts. The code did not
  change. The guide now names two limits: a request whose span has no audit ID goes unnoticed, and a
  tool error does not change what the API server decided. See
  [the guide](docs/ops/k8s-tool-call-binding.md#results).
