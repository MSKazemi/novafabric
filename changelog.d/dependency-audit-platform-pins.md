---
section: Security
---
- The dependency audit now checks every package pinned in the files it reads. A pin for another platform or Python
  version (for example `pywin32`) was skipped without a message, so no advisory for it was seen.
