---
section: Fixed
---

- **A tool call is no longer reported as `allowed` when a request of its trace cannot be placed
  (experimental, Python API).** `bind_tool_calls_to_k8s_audit` left out a request whose parent span was
  missing from the export, absent, used twice or too deep, so a call could read `allowed` while the audit
  log held a refused request that may belong to it. Such a call is now `unknown`, with the new reason
  `request_not_placed`. A request that is known to be outside the call still changes nothing. Run old
  reports again; [the guide](docs/ops/k8s-tool-call-binding.md#results) says what to export.
