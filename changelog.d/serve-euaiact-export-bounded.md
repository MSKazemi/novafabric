---
section: Fixed
---

- **The EU AI Act export no longer holds a run's record files in memory.**
  `POST /api/compliance/euaiact/export` and `nova euaiact export` read them a piece or a line at a
  time. A server with read limits passes over a tool-call line, `evidence.json` or `capsule.yaml` that
  is over them and says so on the run's record (`not_examined` or `manifest_error`) and in
  `incomplete_records`.
