---
section: Fixed
---

- **`nova redact` keeps stored media references true.** When a rescan rewrote or dropped a media file under
  `outputs/`, the model-call record and `capsule.yaml` kept the old SHA-256, so `nova validate` failed on the
  redacted capsule. `nova redact` and the redact action of `nova serve` now move the reference, the `outputs`
  entry and the `evidence_digests` entry with the file, and the redaction proof records the new name and the
  digests of the files as they are left. When `evidence_digests` cannot be written, running `nova redact` again
  lists what the proof accounts for and names any other file,
  also after more than one attempt that could not write them. A capsule an earlier rescan left in that state is
  not repaired.
