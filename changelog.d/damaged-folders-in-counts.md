---
section: Fixed
---

- **A capsule folder that lost `capsule.yaml`, or cannot be read, no longer drops out of counts and
  reports unsaid.** The EU AI Act Art. 12 export says which skipped folders may be damaged capsules,
  the server storage quota counts them (and one unreadable folder no longer zeroes the count), the
  console's AI-BOM status is not `complete` while one exists, the ISO 42001 package names a folder
  that holds only capsule records, and `nova capture` no longer greets the next capture beside one as
  the first. A store that already holds such folders counts more capsules against a quota than before.
