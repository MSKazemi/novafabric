---
section: Fixed
---

- **Run lists read the NovaSeal log once per request.** Checking unsealed capsules for a removed
  seal reread the whole log for every capsule, so lists slowed down as the log grew.
