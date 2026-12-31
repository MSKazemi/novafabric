---
section: Security
---

- **The JanusGraph chart now admits connections from its own namespace only.** Gremlin Server
  asks for no password. A client in another namespace needs an entry in the new
  `networkPolicy.ingressFrom`; `networkPolicy.enabled=false` restores the old behaviour. The
  policy needs a CNI plugin that implements NetworkPolicy.
- **The Fluent Bit DaemonSet drops every capability except the one that reads the spool**, mounts
  no service account token and has a read-only root filesystem.
- **The nginx example of the single-host provisioning module no longer logs query strings or
  Referer headers, and overwrites `X-Forwarded-For`** instead of appending to what a client sent.
