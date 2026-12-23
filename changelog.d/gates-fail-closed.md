---
section: Fixed
---

- Maker-checker verification refuses a stored promotion policy it cannot honour in full:
  a key id list written as a string (it matched signers by substring), an
  `approval_threshold` other than 1 (one approval was accepted anyway) or an unknown key.
  A bypass is no longer honoured when the policy has no numeric
  `bypass_valid_duration_hours` (its window was unlimited) (works today).
- `nova safety-case build`: an `uncertain`, `inconclusive`, `error` or `unknown` consensus
  verdict no longer makes a claim SUPPORTED, and a criterion binding that cannot be read
  counts as not satisfied (experimental).
- `nova assure-case` exits 2 on a misspelled document key such as `defeater`, which used
  to drop every open defeater and exit 0 (experimental).
