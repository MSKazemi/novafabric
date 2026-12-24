---
section: Added
---

- **Made-up test cases for binding MCP tool calls to Kubernetes audit evidence (experimental, Python
  API).** 20 cases in `tests/fixtures/mcp_k8s_correlation/cases.json` cover a read that never reaches
  the API server, tool errors, refusals that the tool reports as a success, a revoked token, delegation
  to another user, and missing, empty or mismatched audit IDs and trace contexts. See
  [the guide](docs/ops/k8s-tool-call-binding.md#results).
