---
section: Security
---

- **A capsule whose finalization fails masks the values that a flag, a key or a name marks.** The manifest
  written with the failure reason now gets the same masking as the manifest of a capsule that finalizes:
  flags in the recorded command and in `command` or `argv` lists, keys and names at any depth. Capsules
  written earlier are unchanged: check the `capsule.yaml` of a capsule with `metadata.finalization_error`.
