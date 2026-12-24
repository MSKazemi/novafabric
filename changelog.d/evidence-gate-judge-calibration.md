---
section: Changed
---

- **`nova eval evidence-gate` no longer passes a score from a judge whose calibration is not known**
  (experimental). A judge's score gives `UNKNOWN` (`judge_calibration_unknown`) unless the evaluator
  card it names is in the local registry; such a card always holds a calibration. This is a
  behaviour change: those scores could be a `PASS_CANDIDATE`. The gate reads the registry without
  writing to it.
