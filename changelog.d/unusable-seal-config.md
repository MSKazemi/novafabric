---
section: Fixed
---

- **A `novaseal.yaml` that is there and cannot be used is no longer read as "no config"** (works
  today): one that cannot be read, is not valid YAML, is empty or is not a mapping. The default log
  was used instead of the configured one, so a capsule whose seal had been deleted read as never
  sealed and could be exported, `nova policy sign` wrote to another store, and
  `nova seal init --force` moved the log to the default place. Now the commands that need the log
  exit `2`, `nova seal init` exits `1` and changes nothing, as does `nova init --force` when a
  signing key exists, the exports
  named below refuse (`seal_config_unusable`), and `nova verify` says what was not checked. A capture
  goes on and records why the capsule is not sealed. Messages name the file and the kind of error
  and quote nothing from it. **What may change for you:** with such a file, `nova verify` exits `1`
  with a report instead of `2`, and `nova backup create` writes an unsigned set and says why. With
  no file at the default place nothing changes.
- **A `NOVAFABRIC_SEAL_CONFIG` that names a missing file is treated the same way when the log is
  looked up** (works today), no longer as "no config". `nova seal init` only warns about it.
- **An unknown top-level key in `novaseal.yaml`, such as `merkel_db`, is named in a warning on
  stderr** when the log is looked up, and by `nova doctor --troubleshoot`, which called the file OK
  and now exits `1` (works today). The lookup still ignores the key; captures stay unsealed. `nova verify`
  says that a removed seal was not checked, and names the key also when `NOVAFABRIC_SEAL_DB_PATH` is set.
- **`nova export-evidence` and the other exports that check the seal refuse every capsule without one while
  the NovaSeal configuration does not load** (works today), with reason `seal_config_unusable`: an unknown
  key, a missing key file or any other error. Before, a removed seal was looked for in the default log only,
  so it could be missed when `merkle_db` was misspelt. Among them are the blob, C2PA, AIBOM, RO-Crate, PROV,
  Inspect, NIST AI RMF, RoPA, system card and examiner exports, `nova export-compliance`, the Python function
  `build_art12_report`, the OTLP export and the MLflow link. A Ray report rejects such a capsule, and it
  cannot become a regression case. `nova eval run` and `POST /api/eval/run` do not pass it. The evidence
  gate, which never passed it, now gives this reason. A `mocked` or `intervention` replay refuses such a capsule, and it takes no
  new score. The NIS2, Annex IV and HIPAA reports, `nova euaiact export`, `nova evidence completeness`,
  `nova audit map`, `nova diff` and the other reports are still written and say on stderr that a removed seal was
  not looked for; run lists do not refuse it. `docs/novaseal-configuration.md` has the list.
  **What may change for you:** on such a host capsules that were never sealed are refused too, because
  nothing tells the two apart. Correct `novaseal.yaml` first. Hosts without one are not affected.
- **`nova assure` fails every capsule without a seal when the place of the NovaSeal log is unknown**
  (works today): exit `1`, `integrity: unverifiable`. That is so with a `novaseal.yaml` that cannot be
  used, a `NOVAFABRIC_SEAL_CONFIG` that names a missing file, and an unknown key. Before, it
  failed such a capsule only if the default log recorded the run. **What may change for you:** on such a
  host a capsule that was never sealed fails too. Correct the configuration first. Hosts without one are not affected.
