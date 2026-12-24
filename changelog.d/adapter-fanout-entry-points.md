---
section: Fixed
---

- CrewAI adapter: `kickoff_for_each`, `kickoff_for_each_async`, `akickoff` and
  `akickoff_for_each` wrote no capsule. Each input now writes its own. A crew built with
  `stream=True` also no longer writes an empty capsule beside the real one.
- AutoGen (AG2) adapter: `run` / `run_iter` and their async twins called without a
  recipient wrote no capsule (works today; relies on the private AG2 method
  `_create_or_get_executor`).
