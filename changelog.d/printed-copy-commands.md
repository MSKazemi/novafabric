---
section: Fixed
---

- **A command that NovaFabric prints for you to copy now runs as printed.** Paths, identities and
  names with a space or a quote are quoted. `nova seal propose` prints `nova seal approve` with
  the capsule as you gave it, with `--key` and `--cert` to fill in and your `--data-dir`, so a
  capsule outside the default store is found again. `nova seal sign --backend sigstore` prints a
  `nova verify` line that names the capsule directory and your `--home`. The hint after
  `nova capture` names the capsule directory instead of the run id.
