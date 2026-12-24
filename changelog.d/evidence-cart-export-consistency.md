---
section: Fixed
---

- **An evidence cart export no longer signs a capsule that changed while it was being exported**
  (works today). The curation record in the bundle named the digest read first, and the bundle could
  hold files written after that. The export is now refused (409) and nothing is signed.
- **An evidence cart export that fails for an unexpected reason, such as a full disk, is now in the
  dashboard audit log** (works today). Before, only the refusals the route knew were recorded.
