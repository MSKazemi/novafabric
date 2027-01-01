---
section: Security
---

- The dashboard list, detail and widget data of `nova serve` clean what somebody wrote for a
  credential below `admin`, with the same rules as the other record views. A `read` or `audit` token
  gets no export and no preview of a dashboard or widget file that the cleaning would change. The
  stored files are not rewritten, and `operate` gets them as they are. Widget group values that the
  cleaning makes read the same, such as two paths shortened to one file name, are numbered `(2)`,
  `(3)`, so they stay separate groups. A command line that the cleaning would change is shown as redacted, and a dry-run validation can answer `update` without the stored document.
