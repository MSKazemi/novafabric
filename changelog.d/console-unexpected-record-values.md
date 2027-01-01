---
section: Fixed
---

- **Console: a value of an unexpected type in a record no longer takes down the view.** A command,
  model-call, tool-call, span or manifest field that held a mapping, list or number where text is
  expected could replace Home, the run list, the run detail, the trace views or the trace comparison
  with an error.
- **Console: an asset named `constructor`, `toString` or `__proto__` no longer breaks the Registry
  tab.**
