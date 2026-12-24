---
section: Fixed
---

- **Evaluation and assurance checks no longer report success on bad or missing input**
  (experimental). These are behaviour changes:
  - Experiment comparison refuses an experiment that records an `item_id` twice.
  - `nova assure-coverage` exits `2` for a graph that names a missing node or repeats a node id.
  - `nova eval offline --check coverage` exits `2` for a directory with neither `capsule.yaml` nor
    `tool-calls.jsonl`.
