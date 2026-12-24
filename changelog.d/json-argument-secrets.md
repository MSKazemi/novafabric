---
section: Security
---

- **`nova capture` masks secret values in a JSON argument** (experimental). The value of a key named
  like a secret flag (`password`, `token`, `api_key`, ...), also in `--config='{"password": "x"}'`, is
  recorded as `[REDACTED:secret-flag-value]`, at any depth; an argument that is almost JSON and names
  such a key is masked whole. The command still gets the real value. A replay that would re-run such a
  command is refused, as for `--password x`. Capsules already written are not changed.
