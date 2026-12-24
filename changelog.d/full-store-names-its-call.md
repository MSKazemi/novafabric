---
section: Fixed
---

- **An incomplete capsule left by a full disk still names its call** (experimental): when the capsule store fills
  during a call that a framework adapter captures, the capture now keeps the small lock file that says which
  call it was. The Ray attempts report then gives the `logical_id` of that attempt, and
  `nova doctor --recover` lists it. Such a capsule stays incomplete: it is not sealed and not exported.
  If the store was already full when the call started, the call may still be unknown.
