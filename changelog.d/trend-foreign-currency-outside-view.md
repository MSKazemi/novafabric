---
section: Fixed
---

- **`nova trend --metric cost --view` no longer counts capsules the view did not select as
  skipped.** A capsule with a cost in another currency was added to `skipped_count` and `warnings`
  even when the view left it out. Only the calls the view selects are now checked, so a capsule
  whose selected calls are all in USD is reported.
