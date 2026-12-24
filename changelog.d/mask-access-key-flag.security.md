---
section: Security
---

- **The value after an `--access-key` style flag is masked in a recorded command** (works today),
  as after `--password`, `--token` and `--api-key`: `--access-key X`, `--s3-access-key=X` and the
  same inside `sh -c`. The workload still receives the real value, and a replay that would re-run
  such a recorded command is refused, as for the other flags. Flags that take a path, such as
  `--private-key` and `--key`, are recorded as before.
