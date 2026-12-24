---
section: Fixed
---

- **`nova diff` no longer passes over content that both runs left out** (experimental). Two runs whose
  A2A or AgentCore digests differed, or two failed runs whose error message was not recorded, as below
  the `forensic` capture level, compared as equal. The report now names them under
  `withheld_not_compared`, and `--assert-no-regressions` exits `2`. An entry with more than 64 withheld
  fields is compared in full.
