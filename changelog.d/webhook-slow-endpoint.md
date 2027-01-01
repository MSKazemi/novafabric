---
section: Changed
---
- One slow webhook endpoint no longer holds up the others. Up to four webhooks are sent to
  at once, each one delivery at a time, and `queue_max` now bounds the waiting sends and
  retries of each webhook separately.
