---
section: Fixed
---

- **The dashboard no longer shows a collector as "Detected" from an old health file.** A file whose
  write time or `last_heartbeat` is more than 120 seconds old is shown as stale, with the age of the
  last update; one whose age cannot be told (unreadable heartbeat, or a time in the future) is shown
  as unknown. The Storage tab no longer cites a `nova collector status` command, which does not
  exist. `GET /api/infra/collector` adds `stale` and `age_seconds`. A tool that writes the
  health file less often than every 120 seconds will be shown as stale between writes.
