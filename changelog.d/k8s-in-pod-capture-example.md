---
section: Added
---
- **Example: `nova capture` inside a Kubernetes Job (experimental, not yet run on a cluster).**
  `examples/k8s-in-pod-capture` has two Jobs for a throwaway kind cluster. Their pods run as a
  non-root user without a service account token, extra rights or a writable root file system. One
  makes a model call and an MCP tool call against stand-ins; the other is not Python, and its
  capsule says `wire_capture: not-reported`. An offline check reads the exported capsules and
  lists what it does not cover. The reason text of `not-reported` now also names a hooks report
  that could not be read.
