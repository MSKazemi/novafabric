---
section: Security
---

- **A restore after the home was moved finds the erasure receipts again.** A set taken before a
  crypto-shred has no copy of the receipt, so a restore into another directory failed and left the
  erased key in that directory. The receipt is now also read from the present home
  (`NOVAFABRIC_HOME`) when it matches the audit record's capsule and time and names a key of the
  restored key store. Receipts are not signed, so restore only with a present home that no one else
  can write to. When the receipt cannot be read or does not match, the restore fails, says that the
  restored home may hold the key and says what to do
  ([guide](docs/ops/backup-restore.md#a-shred-whose-receipt-is-not-found)). Sweeps that run after a
  move, with the receipt written at the time of the shred or by a later sweep, do not stop the
  restore. Keep one audit log per deployment; the guide says what a shared one leaves open.
