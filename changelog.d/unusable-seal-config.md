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
  (`seal_config_unusable`), and `nova verify` says what was not checked. A capture
  goes on and records why the capsule is not sealed. Messages name the file and the kind of error
  and quote nothing from it. **What may change for you:** with such a file, `nova verify` exits `1`
  with a report instead of `2`, and `nova backup create` writes an unsigned set and says why. With
  no file at the default place nothing changes.
- **A `NOVAFABRIC_SEAL_CONFIG` that names a missing file is treated the same way when the log is
  looked up** (works today), no longer as "no config". `nova seal init` only warns about it.
- **An unknown top-level key in `novaseal.yaml`, such as `merkel_db`, is named in a warning on
  stderr** when the log is looked up, and by `nova doctor --troubleshoot`, which called the file OK
  and now exits `1` (works today). The lookup still ignores the key; captures stay unsealed. When
  `merkle_db` is not set, `nova verify` says that a removed seal was not checked.
- **Exports refuse every capsule without a seal while the NovaSeal configuration does not load**
  (works today), with reason `seal_config_unusable`: an unknown key, a missing key file or any other
  error. With a misspelt `merkle_db`, a capsule whose seal had been removed could be exported. The
  Article 12 report, `nova export-compliance iso42001 --capsule`, the OTLP export and the MLflow link
  refuse too, a Ray report rejects such a capsule, and it cannot become a regression case. `nova eval
  run` and `POST /api/eval/run` do not pass it. The evidence gate, which never passed it, now gives this reason. The other regulatory reports are still written,
  and run lists still show it as not sealed.
  **What may change for you:** on such a host capsules that were never sealed are refused too, because
  nothing tells the two apart. Correct `novaseal.yaml` first. Hosts without one are not affected.
- **`nova assure` fails every capsule without a seal when the place of the NovaSeal log is unknown**
  (works today): exit `1`, `integrity: unverifiable`. That is so with a `novaseal.yaml` that cannot be
  used, a `NOVAFABRIC_SEAL_CONFIG` that names a missing file, and an unknown key while `merkle_db` is
  not set. Before, it failed such a capsule only if the default log recorded the run. **What may
  change for you:** on such a host a capsule that was never sealed fails too. Correct the
  configuration first. Hosts without one are not affected.
