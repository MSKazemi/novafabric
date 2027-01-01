---
section: Added
---

- **A Ray Serve join links one client call to an ingress and a model receipt (experimental).** A
  decorated deployment can declare `role="ingress"` or `role="model"`. A request with one client
  call, handled by one of each in the same application, then reads `correlated` instead of
  `ambiguous`. Without declared roles nothing changes. The role is recorded as declared and is not
  checked.
