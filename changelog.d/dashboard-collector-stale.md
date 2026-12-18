---
section: Fixed
---

- **The dashboard no longer shows a collector as "Detected" from an old health file.** A file whose
  write time or `last_heartbeat` is more than 120 seconds old is shown as stale, with the age of the
  last update. `GET /api/infra/collector` adds `stale` and `age_seconds`. A tool that writes the
  health file less often than every 120 seconds will be shown as stale between writes.
