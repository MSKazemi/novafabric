---
section: Added
---

- **Ray Train: name the Tune trial of a run** (experimental). A training worker cannot read it,
  so the loop passes it to `record_tune_trial`, and it is recorded as `self_reported`. The
  completeness report lists the trials it saw, and capsules of two trials read `partial`.
