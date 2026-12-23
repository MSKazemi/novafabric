---
section: Fixed
---

- **Webhook and email alerts are no longer lost or misreported (experimental).** Disabling a server
  webhook now stops the retries already queued for it. A locked delivery-log database no longer
  cancels a retry or drops an event for every webhook, and an event that cannot be queued is audited.
  An alert email that the relay refuses for some recipients is recorded as failed, not delivered.
