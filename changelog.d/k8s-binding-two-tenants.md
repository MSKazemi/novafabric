---
section: Fixed
---

- **A tool call is no longer reported as `allowed` on another tenant's Kubernetes audit record
  (experimental, Python API).** When one envelope covered several namespaces, a call that stated no
  namespace, or stated it only in the request as sent, could be linked to a request in another
  namespace and be `allowed`. So could an audit ID that a span outside the recorded calls also
  carries, or a span with two different audit IDs. These are now `unknown`, with the new reasons
  `namespace_not_stated` and `audit_id_outside_call`. An envelope with several namespaces now needs
  the namespace in the call. See
  [the guide](docs/ops/k8s-tool-call-binding.md#more-than-one-tenant).
