---
section: Added
---

- **The Airflow receipt and completeness gate tell task-loop iterations apart (experimental).** A receipt written in
  an Airflow 3.4 task loop names the loop execution, the trajectory and the iteration, and
  `completeness.evaluate` asks for the capsules of every iteration that Airflow reports, so a complete loop of
  unmapped tasks can `PASS` and a missing iteration is named. A capsule from before a rerun does not stand in for a
  lost one of the rerun. Never a `PASS`: a receipt without its iteration, a rerun that replaced iterations, a mapped
  task in a loop, and tries whose capsules started in the wrong order. A check that cannot read its own position in
  the loop is `UNKNOWN`. Receipts and directory names outside a loop are
  unchanged. Not run on a real Airflow loop yet.
