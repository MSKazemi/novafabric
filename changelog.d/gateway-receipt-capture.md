---
section: Added
---

- **AI gateway receipts can be stored in the run capsule (experimental).**
  `record.gateway_receipt(...)` adds a receipt that your code reports to the current run's
  `gateway_receipts.jsonl`, under that run's id, where the secret scanner reads it and a
  capsule seal covers it. A refused receipt is counted as a drop and never stops the
  workload. Nothing observes a gateway by itself. See
  [AI gateway receipts](docs/gateway-receipts.md).
