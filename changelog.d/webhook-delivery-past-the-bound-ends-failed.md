---
section: Changed
---

- **A webhook delivery past `webhooks.queue_max` ends `failed`.** When that many sends or retries
  already wait for one webhook, a further delivery is not sent or not retried. Its row says why,
  and it can be redelivered.
