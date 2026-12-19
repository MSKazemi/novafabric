---
section: Changed
---

- **`POST /api/runs/{run_id}/validate` is bounded.** A `lineage.jsonl` over 16,000,000 bytes is
  refused with 413 (`nova validate` has no such limit), and validation no longer runs on the event
  loop, so other requests are answered meanwhile.
