---
section: Added
---

- **Experiment records say how much of the dataset was scored** (experimental). `nova experiment run` records
  `item_counts` (`attempted`, `errored`, `not_evaluated`, `scored`), and `run` and `show` print
  them, so a pass rate over the successful items cannot read as a pass rate over all of them. The
  field is optional and older records still load; an earlier release cannot load a record that
  has it.
