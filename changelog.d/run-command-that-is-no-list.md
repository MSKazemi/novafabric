---
section: Fixed
---

- A `capsule.yaml` whose `command` is a number, a text or a mapping no longer breaks the dashboard's run list. The
  text filter and the reports by agent answered an error, and the Runs screen could not draw the row. The run list
  now always gives `command` as a list of words.
