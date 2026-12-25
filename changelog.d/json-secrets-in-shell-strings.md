---
section: Security
---

- **`nova capture` masks secret values in JSON inside an `sh -c` command string** (experimental). The value of a
  key named like a secret flag, as in `sh -c "agent --conf '{\"password\": \"x\"}'"`, was recorded as typed; it is
  now `[REDACTED:secret-flag-value]`, as in a JSON argument of its own. Single, double and escaped quotes, `--conf={...}`,
  `NAME='{...}'`, `$(...)` and a command line inside the command line are read. The command still gets the real
  value, a value that is only a `$VAR` stays, and a batch client's error message is searched for the values. A replay
  that would re-run such a command is refused. JSON with spaces in a here-document or in `python -c` code is not
  read. Capsules already written are not changed.
