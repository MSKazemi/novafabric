---
section: Fixed
---

- **A library that raises while its capture hook is installed no longer stops the run.** If a library
  NovaFabric patches raised something other than `ImportError` or `AttributeError` on import (a
  `TypeError` or `RuntimeError`, say), every `@agent(capsule_dir=...)` and framework adapter call
  raised before your code ran and left an empty capsule directory. Your code now runs, only that
  library's hook is left out, anything it had patched is restored, and a warning names the library
  and the exception type. The capsule records what is missing: one dropped record in
  `capture-health.json` and `metadata.wire_capture: scoped-truncated`. A hook plugin whose
  `install()` raises now has its `uninstall()` called.
