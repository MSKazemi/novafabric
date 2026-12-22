---
section: Fixed
---

- **A deferred capture hook can no longer make an SDK import raise `RecursionError`.** If the hook
  module was loaded a second time in one process (removed from `sys.modules`, or reloaded), its two
  import finders asked each other for the module until the stack ran out.
- **A check such as `importlib.util.find_spec("openai")` no longer uses up a deferred capture hook.**
  Under `--fast-emit`, the SDK's real import that followed was not instrumented.
