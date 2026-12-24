---
section: Fixed
---

- **`novaseal_batch_signer` with `fail_open: false` tells the client not to resend a batch it can never
  sign (experimental).** A batch with a string that is not valid UTF-8 was refused with an error the OTLP
  receiver reports as "unavailable, try again", so a client could resend it for ever. That error is now
  permanent, and the client drops the whole batch. A signer failure is still retryable.
