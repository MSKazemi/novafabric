---
section: Fixed
---

- **The dashboard's trace comparison now always says what it compared.** It reads span names,
  nesting and duration only, and said so only when it found no difference or the runs differed.
  Beside a result that found a changed, added or removed span it now also says it does not compare
  what the spans contain (status, attributes, inputs or outputs).
