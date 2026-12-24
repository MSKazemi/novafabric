---
section: Fixed
---

- **The Annex IV export no longer says that the law has 15 elements.** Annex IV of the EU AI Act has
  nine points. Code, command output, the dashboard and the docs called our 15 elements "mandatory", and
  the safety-case template cited points 10 to 15, which do not exist. The 15 elements are now called
  NovaFabric's own checklist: 1 to 9 follow the nine points, and the titles of 10 to 15 say that they are
  NovaFabric's own and name the point or article they come from
  ([table](docs/cli-reference.md#the-15-elements-and-the-nine-points-of-annex-iv)). `nova export-annex-iv`
  and its PDF say that the number of complete elements is not a measure of compliance.
- **Only texts change:** element ids, fields, statuses, counts and exit codes stay the same, and safety
  cases built earlier verify as before. A program that compares the `element_title` of elements 10 to 15,
  or reads the "elements complete" line, must be changed: use `element_id` and `completeness_flag`.
