---
section: Fixed
---
- **A reply returned unread from an `@agent` function or a framework adapter run is no longer lost.** The capsule was closed to writes before the unread replies were recorded, so the call was only counted as dropped. It is now recorded as `partial`, without prompt or reply text unless the run started with `NOVA_CAPTURE_LEVEL=forensic`.
