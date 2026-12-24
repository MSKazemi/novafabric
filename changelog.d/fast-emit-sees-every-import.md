---
section: Fixed
---

- **`nova capture --fast-emit` records an SDK however the workload loads it, and says when it could
  not** (works today). The flag patches an SDK when the workload imports it. It missed one
  found by another import finder in front of ours, one loaded after the workload reset
  `sys.meta_path`, one whose loader only has `load_module`, and one imported a second time as a new
  module. These are now recorded. When the process ends, each SDK it loaded is checked:
  if one is not patched, or was patched only some time after its load, `capture-health.json` counts a
  lost record. A module of your own that only has the name of an SDK does not count. Each nested
  import takes two more stack frames in such a process: a chain of imports can be 124 modules deep
  instead of 165 at Python's default recursion limit. The default, without the flag, is unchanged: it
  imports every installed SDK when the process starts.
