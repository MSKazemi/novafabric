---
section: Fixed
---

- **`novaseal_batch_signer` with `fail_open: true` no longer refuses a whole batch because of one string
  that is not valid UTF-8 (experimental).** The OTLP receiver accepts such a string, but the conversion
  before signing does not, and that failure ignored `fail_open`: no record of the batch was forwarded,
  including those of other senders. The batch is now forwarded, and only the `ResourceLogs` that holds
  the string is unsigned, with a warning. With `fail_open: false` the batch is still refused.
