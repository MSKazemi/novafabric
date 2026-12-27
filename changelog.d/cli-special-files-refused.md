---
section: Fixed
---

- **A config, token, key or dataset path that is a pipe or a device is refused.** A link to
  `/dev/zero` ran the command out of memory with a `MemoryError` traceback, and a named pipe left it
  waiting for ever. The server config, the `nova serve` and server token files,
  `nova server scim-map-group --config`, `--masking-config`, `nova experiment run --dataset`, the
  `nova init` and `nova seal init` keys, `novaseal.yaml` and `nova doctor` now report one line and
  the command's usual exit code. Links to regular files still work. A dataset may be at most
  256 MiB and each of the other files at most 4 MiB. Upgrade step: if you passed one of these
  through a pipe or `<(…)`, write it to a file first.
