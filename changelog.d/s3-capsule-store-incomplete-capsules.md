---
section: Fixed
---

- **The experimental S3 capsule store no longer reports an incomplete capsule as whole.** When a
  stored object was deleted or truncated, or a commit overwritten, after publishing, `GET
  /v0/capsules` could keep showing the capsule with its original status, and a child upload accepted
  it as its parent. The list now marks such a capsule `unreadable` and the parent check treats it as
  absent; a get already refused it. A change at the same size is still found only when the capsule is
  read. Each list request now also lists the stored file objects. The default filesystem store is
  unchanged.
