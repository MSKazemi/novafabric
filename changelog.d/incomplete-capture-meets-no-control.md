---
section: Fixed
---

- **A capture that stopped part way no longer satisfies an audit control or a compliance report.**
  `nova audit map` takes no evidence from a capsule with `metadata.capture_incomplete`, or with
  record streams and no `capsule.yaml`, and says why; safety-case claims on it are `CONTESTED`, and
  the compliance reports mark what they read from it as partial. If a gate starts failing, capture
  the run again. See [`nova audit map`](docs/cli-reference.md#nova-audit-map).
