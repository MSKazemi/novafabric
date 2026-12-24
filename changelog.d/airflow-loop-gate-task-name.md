---
section: Fixed
---

- **The Airflow provider's README names the gate task of a task loop correctly.** Airflow names it after the
  `until` function, for example `refine.good_enough`, and uses `__loop_gate` only when there is no
  usable name. With the name from the old text in `not_captured`, the completeness gate did not pass.
