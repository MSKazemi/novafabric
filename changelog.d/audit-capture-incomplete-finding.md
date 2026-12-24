---
section: Added
---

- **`nova audit` names each capsule it skipped as incomplete** (experimental). When a finished capsule still
  covered a control, the JSON report did not say that another capsule was left out. Each such
  capsule now gets a non-blocking `capture_incomplete` finding, with the controls it holds
  evidence for in `control_ids`. No verdict, score or exit code changes. An older
  `nova audit verify` does not accept a report that holds the new code. See
  [`nova audit map`](docs/cli-reference.md#nova-audit-map).
