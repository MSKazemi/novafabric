---
section: Security
---

- **Every reader of a capsule manifest stops at 16 MiB (works today).** A `capsule.yaml` or `capsule.json` over that
  is refused with a message that names the file and the limit; several commands read it whole, whatever its size.
  `nova import` imports such a capsule byte for byte and reports that it did not read the manifest. `nova model` and
  `nova embodied` had a 64 MiB limit.
  `nova retention` read one of up to 32 MiB: over 16 MiB it is now listed as unreadable, and no crypto-shred is done
  for a capsule that names a PII subject while it exists.
