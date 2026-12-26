---
section: Security
---

- **A receipt of another capsule's shred is used only when it names a key of the restored store**
  (experimental). Where the audit log lacks the record of a shred, a receipt of another deployment at the
  logged path, or copied into the restored home, that listed the same capsule made the restore exit 0 with
  the key still there, or destroy another subject's key. It now fails. **It also fails for a set taken after
  the shred**, with the right receipt too, because nothing shows that the receipt is this deployment's; the
  refusal says what to check
  ([guide](docs/ops/backup-restore.md#a-shred-whose-receipt-is-not-found)).
