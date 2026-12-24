---
section: Security
---

- **The reverse-proxy examples no longer compress API answers (experimental).** The OpenTofu
  module's Caddy example compressed everything; it now compresses only the dashboard's own script,
  style and font files, and the nginx example and the Ansible role's site turn compression off. The
  length of a compressed answer can reveal something about its content. **If you copied the Caddy
  example, make the same change in your own file**, and see that no other proxy, ingress or CDN
  compresses `/api`. `nova serve` and `nova server start` never compressed HTTP answers; they now do
  not compress WebSocket messages either.
