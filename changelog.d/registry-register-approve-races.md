---
section: Fixed
---

- **Registry writes that run at the same time no longer slip past their checks.** Registering one
  `name@version` twice at once reports a duplicate instead of a database error, cannot reuse a version
  that reached production meanwhile, and identical prompt registrations make one version.
  `nova approve` no longer records a sign-off for an asset unregistered while it ran, and
  `nova promote approve` never promotes content registered after it checked the signatures.
- **`nova promote direct --significance-gate` no longer accepts an older pass over a newer failure
  on too little evidence.** When a suite's latest evaluation failed, that suite's results must show
  it is noise (`ACCEPT_H0`; with the defaults, 17 passes before one failure), else use `--force`.
