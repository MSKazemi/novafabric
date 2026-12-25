---
section: Added
---

- **The KG tab runs the anomaly scan, the attack path and the blast radius of a run (works today).** A new
  panel, **Analyse a run's lineage**, calls the three read-only routes the server already had for
  `nova kg detect`, `nova kg attack-path` and `nova kg blast-radius`, and shows the answer in words and in a
  table. It also shows the command line to copy. The anomaly scan needs no optional extra; the other two need
  the `spkg` extra on the server, and the panel says so when it is missing. Before, these three commands had
  only a form that builds the command.
