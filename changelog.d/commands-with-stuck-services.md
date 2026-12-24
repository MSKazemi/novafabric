---
section: Fixed
---

- **Commands end when a service they hand data to is stuck or its URL is malformed** (works today).
  `nova audit-log tail --syslog` waited without a limit for a receiver that read nothing; it now stops after 30 seconds
  with exit 2. Signing with an `aws_kms` profile waited 60 seconds for each attempt to connect; it now waits 10, with
  the same number of attempts. `nova lineage emit-openlineage` ended in a traceback for a malformed URL or a server that
  does not speak HTTP; it now reports a failed delivery with exit 1.
