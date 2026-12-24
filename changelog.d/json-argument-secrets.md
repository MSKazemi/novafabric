---
section: Security
---

- **`nova capture` masks secret values in a JSON argument** (experimental). The value of a key named
  like a secret flag (`password`, `token`, `api_key`, ...) in an argument such as
  `'{"password": "x"}'` or `--config='{"password": "x"}'` is recorded as
  `[REDACTED:secret-flag-value]`, at any depth. An argument that is almost JSON and names such a key
  is masked whole. The recorded message of a batch or Kubernetes client that refuses a job is cleaned
  of the same values, and ordinary words and longer numbers in it now stay readable. More flag names
  count as secret. The command still gets the real value. A replay that would re-run such a command
  is refused, as for `--password x`. Capsules already written are not changed.
