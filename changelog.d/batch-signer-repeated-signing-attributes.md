---
section: Fixed
---

- **A batch that `novaseal_batch_signer` signs verifies even when the sender repeated a signing
  attribute (experimental).** OTLP lets a sender put `nova.batch.signature` or
  `nova.batch.signing_key_id` on a resource more than once. The processor replaced only the first
  copy and `novafabric-verifier` reads the last one, so the batch was forwarded as signed and then
  reported `INVALID`. The processor now removes every copy before it writes its own.
