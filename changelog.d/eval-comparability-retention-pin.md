---
section: Fixed
---

- **`nova eval compare` refuses results of different suite builds.** Files whose `suite_version`
  or `oci_digest` differ are reported as not comparable (exit `2`, `comparable: false` in the
  API) instead of passing or failing. The NIST AI RMF export no longer reads a not-comparable
  regression report as "no regression", and the default `regression_gate` policy denies one.
- **`--significance-gate` counts one dataset version per suite.** Results measured on another
  dataset version than the suite's newest result no longer outweigh a newer failure, or enter
  the SPRT sequence. A `--scores-file` sequence is not filtered.
- **`nova retention apply` exits `1` on `ambiguous_binding`.** An item with both a `purge` and a
  `crypto-shred` binding due is left alone and the command now fails; `--dry-run` warns.
- **`nova assure-baseline pin --out` warns before it overwrites an existing file.**
