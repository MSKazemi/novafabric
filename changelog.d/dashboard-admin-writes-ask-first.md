---
section: Changed
---

- **The Admin tab of the dashboard asks before it writes.** **Migrate capsule**, **Ingest**, **Assign** and
  **Revoke** (role) used to send their request on one click. Each now opens a dialog that says what changes,
  where it is written and which `nova` command does the same; Cancel sends nothing. The API routes are
  unchanged: a direct call still takes effect at once.
