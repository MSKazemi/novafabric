---
section: Fixed
---

- **Webhook deliveries waiting at a server restart can be redelivered,** except those with a payload
  over 64 KiB. They stayed `pending` or `retrying`, which redelivery refused. A shutdown now ends
  them `failed`; rows a killed process left are accepted once more than an hour overdue.
- **The number of webhook deliveries waiting for a retry is bounded by `webhooks.queue_max`, per
  webhook.** A dead endpoint no longer makes the server's memory grow with every event.
