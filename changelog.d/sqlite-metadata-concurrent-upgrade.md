---
section: Fixed
---

- **Two metadata upgrades started together on SQLite both succeed.** The second one could read the
  old schema version and stop with "expected to match one row". It now waits for the first, and an
  upgrade that stops part-way leaves the database as it was.
