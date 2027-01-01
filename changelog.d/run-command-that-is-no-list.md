---
section: Fixed
---

- A `capsule.yaml` whose `command` is a number, a text or a mapping no longer breaks the dashboard's
  run list. A number or a mapping there could make the text filter or the reports by agent answer an
  error, a text was read letter by letter, and the Runs screen could not draw the row. The run list
  now always gives `command` as a list of words.
