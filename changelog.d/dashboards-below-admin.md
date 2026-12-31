---
section: Security
---
- The dashboard list, detail and widget data of `nova serve` clean what somebody wrote for a
  credential below `admin`, with the same rules as the other record views. A `read` or `audit`
  token gets no export and no preview of a dashboard or widget file that the cleaning would
  change. The stored files are not rewritten, and `operate` gets them as they are.
