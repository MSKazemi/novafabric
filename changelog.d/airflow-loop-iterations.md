---
section: Added
---

- **The Airflow receipt and completeness gate tell task-loop iterations apart (experimental).** A receipt written in
  an Airflow 3.4 task loop names the loop execution, the trajectory and the iteration, and
  `completeness.evaluate` asks for the capsules of every iteration that Airflow reports, so a complete loop can
  `PASS` and a missing iteration is named. A receipt without its iteration, a rerun that replaced iterations, and
  iterations whose capsules started in the wrong order give `UNKNOWN`. Receipts and directory names outside a loop are
  unchanged. Not run on a real Airflow loop yet.
