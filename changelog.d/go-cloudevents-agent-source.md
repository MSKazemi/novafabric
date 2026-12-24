---
section: Fixed
---

- **The Go CloudEvents mapping writes and reads the same `source` as the Python one for every agent id.**
  Go wrote `agent-é` as `nova://agent/agent-%C3%A9`, so the id changed between the two languages, and for
  an id such as `a%zz` it returned an event with an empty `source` and no error. The id is now used
  unescaped, as in Python. An agent id the schema does not allow (empty, whitespace, control characters)
  is an error in both directions. The Go CloudEvents SDK still cannot decode a `source` that is not a
  valid URL, such as `a%zz`, and reports that; it drops a trailing `#`.
