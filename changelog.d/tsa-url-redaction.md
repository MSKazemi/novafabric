---
section: Security
---

- **The timestamp authority URL is stored, logged and shown without its credentials.**
  `nova export-evidence --timestamp` records `timestamp_tsa_url` without user name, password, query
  and fragment; the request to the authority uses the URL as configured. The HTTP client's request
  log, timestamp error messages, the message for a `config.yaml` that is not valid YAML and
  `nova export-retention` do the same, the last one for older bundles too. A path is kept, so do not
  put a key in it. Bundles written earlier are not changed: if one holds a credential, rotate it and
  export the capsule again.
- **Other service URLs with credentials are no longer repeated.** A failed or logged Rekor publish
  (`NOVA_REKOR_URL`) and the storage status of `nova serve` (`NOVA_S3_ENDPOINT_URL`) leave them out.
