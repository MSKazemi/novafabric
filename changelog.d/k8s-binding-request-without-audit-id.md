---
section: Fixed
---

- **A tool call with an HTTP request span that has no audit ID is no longer reported as `allowed`
  (experimental, Python API).** `bind_tool_calls_to_k8s_audit` judged such a call by its other requests
  only, since v0.111.0. It is now `unknown`, with the new reason `request_without_audit_id`, because
  the request may be one to the API server that the report cannot show. This includes a call that also
  asks a backend other than Kubernetes, and one whose MCP transport over HTTP is traced. A refused call stays `denied`.
  Run old reports again; [the guide](docs/ops/k8s-tool-call-binding.md#results) says what to record.
