---
section: Fixed
---

- **A very long request path no longer stalls a captured or replayed call (experimental).**
  The check for an AWS Bedrock route took time quadratic in the length of the path: a
  192 KB path that repeats `/model/arn:x` held the workload's own call for over 40 seconds. It is
  now linear and recognises the same routes.
