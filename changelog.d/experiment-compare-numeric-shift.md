---
section: Fixed
---

- **`nova experiment compare` prints the means and drift of a numeric metric.** It printed only a
  green `SPRT verdict: continue`, even when the mean fell from 0.9 to 0.1, although that test
  reads pass/fail outcomes and had none. It now prints both means, the shift and whether it is
  drift, and says the SPRT was not applied. Exit codes and `--json` output are not changed.
