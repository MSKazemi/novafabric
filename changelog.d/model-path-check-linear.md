---
section: Fixed
---

- **A very long request path no longer stalls a captured or replayed call (experimental).** The
  check for an AWS Bedrock route now takes time linear in the length of the path, and recognises the
  same routes.
