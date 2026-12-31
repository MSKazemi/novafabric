---
section: Fixed
---

- **`nova evidence bind-custody --provenance` rejects an unknown value.** With `--custodian` it
  raised an error from inside the program, and without it the value was dropped. It now exits 2
  and names the accepted values. `--role` or `--provenance` given without `--custodian` now says
  that they are not recorded.
