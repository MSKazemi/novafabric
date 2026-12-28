---
section: Fixed
---

- **A config, token, key or dataset path that is a pipe, socket or device is refused.** A link to
  `/dev/zero` ran the command out of memory with a `MemoryError` traceback, and a named pipe left it
  waiting for ever. This covers the server config, the `nova serve` and server token files,
  `nova server scim-map-group --config`, `--masking-config`, `nova experiment run --dataset`,
  `novaseal.yaml`, `nova doctor`, and the keys and certificates used to sign, seal and verify. A
  command now reports it and exits with its usual code. `nova capture` keeps the capsule and says
  why it is not sealed; before, a pipe as the sealing key left it waiting after your command had
  ended. Links to regular files still work. A dataset may be at most 256 MiB and each of the other
  files at most 4 MiB, and `promote_failure` refuses to grow a dataset past that limit. Upgrade
  step: if you passed one of these through a pipe or `<(…)`, write it to a file first.
