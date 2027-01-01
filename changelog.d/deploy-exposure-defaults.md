---
section: Security
---

- **The JanusGraph chart now admits connections from its own namespace only.** Gremlin Server
  asks for no password. A client in another namespace
  needs an entry in the new `networkPolicy.ingressFrom`; the list replaces the default, so name the
  release namespace too if its pods must keep access. `networkPolicy.enabled=false` restores the
  old behaviour. The
  policy needs a CNI plugin that implements NetworkPolicy.
- **The Fluent Bit DaemonSet drops every capability except the one that reads the spool**, mounts
  no service account token and has a read-only root filesystem.
- **The nginx example of the single-host provisioning module keeps query strings and Referer
  headers out of its access log, and overwrites `X-Forwarded-For`** instead of appending to what a client sent.
- **The planned collector manifests in `deploy/k8s` gain a NetworkPolicy** that admits their own
  namespace only; their guide says the collector has no authentication.
