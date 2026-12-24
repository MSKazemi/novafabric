---
section: Fixed
---

- **A cycle comparison reports current failures when the earlier cycle declares no evaluation
  results** (experimental). A failing case without an open remediation is now listed as a gap, so
  `nova diff --cycles --assert-no-regressions` exits `1` rather than `2`, and a `not_run` case is
  listed as unknown.
