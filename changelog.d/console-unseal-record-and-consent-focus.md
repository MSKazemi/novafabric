---
section: Fixed
---

- **The console no longer says "Not sealed" when `unseal-record.json` cannot be used.** Evidence →
  Evidence of a run, the Seal tab check and the capsule explorer say "Not checked: the unseal record
  cannot be used" and show the server's message. `POST /api/runs/{run_id}/verify` adds
  `unseal_record_unusable: true` to that answer.
- **The Seal tab check and the capsule explorer no longer say "Not sealed" for a seal that was
  removed.** When the NovaSeal log holds the run's seal and no record explains why it is gone, they
  report a failure: "A seal was logged for this run and is gone". The verify answer adds
  `seal_logged_and_gone: true`.
- **Every console screen now names each state of a missing seal.** A seal removed on purpose reads
  "Unsealed", a kept seal that no record explains reads "A seal was removed and no record explains
  it", and a finding that cannot tell reads "Cannot tell whether this run was sealed". Evidence of a
  run also shows the server's reason when the log that could show a removal was not read.
- **The "Verify receipts" button keeps the keyboard focus while the check runs.**
