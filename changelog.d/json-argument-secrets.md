---
section: Security
---

- **`nova capture` masks secret values in a JSON argument** (experimental). For
  `agent '{"password": "x"}'` and `agent --config='{"password": "x"}'` the value was recorded in
  `capsule.yaml` and `trace.jsonl` unless it had a known token shape. The value of a key named like a
  secret flag (`password`, `token`, `api_key`, ...) is now recorded as `[REDACTED:secret-flag-value]`,
  at any depth, also when white space comes before the JSON. The command still gets the real
  value. A replay that would re-run such a command is now refused, as for `--password x`. Capsules
  already written are not changed.
