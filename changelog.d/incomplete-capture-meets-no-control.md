---
section: Fixed
---

- **A capture that stopped part way no longer satisfies an audit control or a compliance
  report.** A capsule with `metadata.capture_incomplete`, or with record streams and no
  `capsule.yaml`, was scored like a finished one, so `nova audit map` could exit 0 on it. The
  audit now takes no evidence from it and says why; safety-case claims are `CONTESTED`; and the
  Art. 12, NIS2, Annex IV, GDPR Art. 30, HIPAA, NIST AI RMF, adverse-action and CAT reports mark
  what they read from it as partial or incomplete, with the reason. `nova euaiact export` lists
  a run marked `capture_incomplete` with that reason beside its status (a directory with no
  `capsule.yaml` is still not listed). If a gate starts failing,
  capture the run again. See [`nova audit map`](docs/cli-reference.md#nova-audit-map).
