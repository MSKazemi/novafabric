---
section: Fixed
---

- **The multi-tenant refusal and `GET /api/doctor` now also name the 3D topology snapshots, the
  exports folder and the OTLP log files** (experimental), and the posture lists the TSA nonce store
  and the collector health file as `agnostic`. Multi-tenant mode was already refused, and
  single-tenant use, the default, is unchanged.
