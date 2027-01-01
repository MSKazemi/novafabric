---
section: Fixed
---

- **"Why NovaFabric?" commands now work in the order shown.** The capture command wrote to the default
  capsule store while every later command read `capsules/…`; it now passes `--output-dir capsules`.
  The page also says its agent paths are stand-ins, names the signing key `nova init` creates, and no
  longer says a capsule keeps the log file a run read.
