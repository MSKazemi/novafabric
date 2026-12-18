---
section: Added
---

- **The single-host Ansible role can put a TLS reverse proxy in front of the server
  (experimental, off by default).** With `novafabric_proxy_enabled: true` it installs nginx,
  terminates TLS with your certificate and forwards to the loopback listener. It refuses
  settings that would expose anonymous access through the proxy (`insecure_no_auth`,
  `demo_device_grant`, `metrics_exempt`), and removes its own site when turned off or
  uninstalled. It has not yet been run against a real nginx. See
  [the role README](deploy/ansible/README.md#tls-reverse-proxy-opt-in).
