---
section: Security
---

- **Recorded or typed text can no longer restyle, hide or add lines to a yes/no question** (works today).
  `nova suggest-register` printed the names of captured tools and models as Rich markup, with their control
  characters and line breaks, right above `Register?`, so a captured name could hide itself or look like the
  command's own words. The same text is now literal and on one line, with line breaks, control, invisible and blank-looking
  characters and runs of spaces as escapes. So are the values in the questions of `nova unregister`,
  `nova jobs cancel`, `nova support-bundle --confirm`, `nova promote direct --force` and
  `nova prompt promote --force`. Drafts and registered assets keep the real value.
