---
section: Fixed
---

- **Four evaluation and assurance checks no longer report success on bad or missing input.**
  These are behaviour changes:
  - Experiment comparison (experimental) refuses an experiment that records an `item_id` twice; the
    evidence gate reports `UNKNOWN`. The last run used to win. It also refuses an item with more than
    one effective score for the metric, where the first score used to win.
  - `nova safety-case` (experimental) backs a claim with a judge evaluation only when the whole
    consensus verdict is `pass`, `passed`, `passing`, `accept`, `accepted` or `safe` (case and
    trailing punctuation other than `?` aside). Punctuation no longer hides a failing verdict
    (`FAIL.`), and an unrecognised verdict is `unknown`.
  - `nova assure-coverage` (experimental) exits `2` for a graph that names a missing node or repeats
    a node id.
  - `nova eval offline --check coverage` (experimental) exits `2` for a directory with neither
    `capsule.yaml` nor `tool-calls.jsonl`.
