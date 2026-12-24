---
section: Fixed
---

- **A `novaseal.yaml` that is there and cannot be used is no longer read as "no config"** (works
  today): one that cannot be read, is not valid YAML, is empty or is not a mapping. The default log
  was used instead of the configured one, so a capsule whose seal had been deleted read as never
  sealed and could be exported, `nova policy sign` wrote to another store, and
  `nova seal init --force` moved the log to the default place. Now the commands that need the log
  exit `2`, `nova seal init` exits `1` and changes nothing, as does `nova init --force` when a
  signing key exists, exports refuse
  (`seal_config_unusable`), and `nova verify` and `nova assure` say what was not checked. A capture
  goes on and records why the capsule is not sealed. Messages name the file and the kind of error
  and quote nothing from it. **What may change for you:** with such a file, `nova verify` exits `1`
  with a report instead of `2`, and `nova backup create` writes an unsigned set and says why. With
  no file at the default place nothing changes.
- **A `NOVAFABRIC_SEAL_CONFIG` that names a missing file is treated the same way** (works today), no
  longer as "no config" when the log is looked up.
- **An unknown top-level key in `novaseal.yaml`, such as `merkel_db`, is named in a warning on
  stderr** when the log is looked up, and by `nova doctor --troubleshoot`, which called the file OK
  (works today). The lookup still ignores the key; captures stay unsealed. When `merkle_db` is not
  set, `nova verify` and `nova assure` say that a removed seal was not checked.
- **Exports refuse every capsule without a seal while the NovaSeal configuration does not load**
  (works today), with reason `seal_config_unusable`: an unknown key, a missing key file or any other
  error. With a misspelt `merkle_db`, a capsule whose seal had been removed could be exported.
  **What may change for you:** on such a host capsules that were never sealed are refused too, because
  nothing tells the two apart. Correct `novaseal.yaml` first. Hosts without one are not affected.
