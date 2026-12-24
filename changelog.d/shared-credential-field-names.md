---
section: Changed
---

- **Records and runners that refuse credential-named fields now use the same list of names as the
  URL mask** (works today). Fetch-provenance records, shared-store access and mutation rows, and
  lab and instrument records also refuse new fields named like `passphrase`, `pwd` or
  `access_key`, and a fetch record refuses `sig`. Ordinary fields such as `key`, `status_code`,
  `signature` and token counts are accepted as before, and records already stored stay readable:
  `novafabric.retrieval.facet_from_capsule` reads a stored fetch-provenance facet.
- **The `docker`, `kubernetes`, `slurm` and `lsf` runners no longer forward a `NOVAFABRIC_*`
  variable named like a passphrase, `PWD` or access key**, as they already did not for tokens,
  passwords and keys. NovaFabric itself reads no variable with such a name. **If your workload
  needs one off-host, name it yourself**: `--runner-option
  extra_env=NOVAFABRIC_MY_PASSPHRASE=...`, or on Kubernetes `secret_env`, which keeps the value
  out of the Job object.
