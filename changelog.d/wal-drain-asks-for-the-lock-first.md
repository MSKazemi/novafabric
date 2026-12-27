---
section: Fixed
---
- **The WAL drain asks about a capsule's retention lock before it downloads the capsule.**
  A row whose lock cannot be confirmed no longer fetches the whole object on every pass.
  What is committed is unchanged.
