---
section: Fixed
---

- **`nova run show` marks unsealed children under a run whose seal was removed (experimental).**
  The child listing without `--with-children` left them unmarked, as under a run that was never
  sealed.
