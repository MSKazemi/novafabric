---
section: Fixed
---

- **A KMS signature is checked against the configured certificate before a seal is written.**
  When `cert_path` was not the certificate of the KMS key, capture reported a sealed capsule that
  could never verify. It now warns, and the capsule is left unsealed.
- **`nova subject-proof` seals its report under the `aws_kms`, `azure_kv` and `gcp_kms` profiles.**
  It used to skip sealing without a message.
- **`NovaSeal.rotate_key` refuses an instance that signs through a backend.** It recorded a
  rotation in the log while the backend went on signing with the old key.
