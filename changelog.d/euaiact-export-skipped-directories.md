---
section: Fixed
---

- **The EU AI Act export says which directories it left out** (works today). A directory in the
  capsules folder with no `capsule.yaml` got no record and no mention. `nova euaiact export` now
  names them on stderr with their number (the first 20 names), and
  `POST /api/compliance/euaiact/export` answers `skipped_directories`. The exported records are
  unchanged.
