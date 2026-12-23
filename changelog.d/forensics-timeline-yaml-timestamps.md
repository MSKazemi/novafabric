---
section: Fixed
---

- **The run forensics timeline no longer drops a run's start and finish when `capsule.yaml` writes them
  unquoted.** `GET /api/runs/{run_id}/forensics-timeline` reported "no parsable created_at" for a
  YAML-native timestamp with a timezone. It is now an event. One without a timezone is still a gap.
