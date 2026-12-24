---
section: Added
---

- **A by-hand check of the Ansible role's TLS proxy in a real nginx (experimental).**
  `deploy/ansible/ci/proxy_check.py` runs the role's site in a pinned nginx container in front of a real
  `nova server`. See [the role README](deploy/ansible/README.md#checking-the-proxy-site).
- **The server guide shows how to list files left in the bucket by an interrupted upload.** A read-only
  script for the experimental S3 capsule store: [server deployment](docs/ops/server-deployment.md#files-left-by-an-interrupted-upload).
