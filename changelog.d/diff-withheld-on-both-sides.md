---
section: Fixed
---

- **`nova diff` says when both runs left content out** (experimental). It printed nothing for two runs
  whose A2A or AgentCore digests differ, or two failed runs whose error message was not recorded, as
  below the `forensic` capture level. It now prints a note and lists them under `not_recorded` in the
  JSON; the exit code of `--assert-no-regressions` does not change. Under a content policy, an entry
  with more than 64 withheld fields is compared in full.
