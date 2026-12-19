---
section: Fixed
---

- **The NIS2 completeness summary no longer says a capsule value is plainly present when the seal
  does not vouch for it.** Where the capsule's seal fails verification, or predates per-file digests
  and the value comes from another file than `capsule.yaml`, the reason now reads
  `present but not verified`. Operator-supplied values, `status` values and the report schema are
  unchanged.
