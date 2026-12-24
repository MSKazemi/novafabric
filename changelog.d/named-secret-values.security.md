---
section: Security
---

- **A secret of unknown shape is masked when it stands directly after its name in captured text (works
  today).** New rule `named-secret-value` (pack 0.14.0) masks the value in `api_key=…`, `API_KEY: …`,
  `client_secret="…"`, `password=…` and `token=…` when it has 8 characters or more, with a digit and a
  letter. Before, such a value was kept unless its own shape was known. Paging tokens (`next_token`),
  digests, references, placeholders, code and values under a quoted JSON key stay readable; the
  [Run Capsule reference](docs/architecture/run-capsule.md) lists what is still missed. A recorded command
  with such an argument (`API_KEY=…`) can no longer be re-run by a mocked replay. **CI replay gates:** a
  capsule written before, or its replay, with anything masked in the output now reads `not_compared`, because the
  rules differ, and `--require-faithful` exits 4: capture it again. Capsules already written are unchanged: check
  any whose output printed a credential this way, and change the credential.
