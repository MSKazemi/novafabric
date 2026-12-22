---
section: Fixed
---

- **`replay_result.yaml` is now written with secret redaction applied to the whole file.** A key
  in a file name, a tool name or an error message of a replay is masked as
  `[REDACTED:<rule>]`. The bare-hex and bare-alphanumeric rules are not applied, so the file's
  digests are kept; `nova scan-secrets` still reads the file.
