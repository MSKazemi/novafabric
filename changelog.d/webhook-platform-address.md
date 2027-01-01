---
section: Security
---

- **A webhook URL can no longer point at a cloud platform service address that is publicly
  routable.** The webhook filter now refuses the same platform addresses as the other outbound
  callers, also written as IPv6. `server.webhooks.allow_internal_targets` still switches the
  filter off. An existing subscription to such an address now fails at delivery.
