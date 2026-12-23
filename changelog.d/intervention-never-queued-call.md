---
section: Fixed
---

- **An intervention on a model call that replay never serves (works today, experimental command) now says
  `substitution_delivered_to_workload: false`, and `nova diagnose --intervene` reports `INCONCLUSIVE`:**
  a call no replay queue holds, for example one of a provider replay does not serve, could be reported
  as delivered, so a re-run that still failed read as `REFUTED` although nothing had been tested.
  The automatic edit of `--intervene` adds no reply, so on a captured call expect `INCONCLUSIVE`.
