---
section: Added
---

- **A harness that compares what Airflow, OpenLineage and NovaFabric can answer after an
  incident (experimental).** `integrations/airflow/compare/run.py` causes the same
  failure and retry on a real Airflow 3.4.1 for each, asks their stored data the same questions,
  scores the answers against what the program did, and measures time, bytes and set-up. The
  method and the cases that NovaFabric is expected to lose are in
  `integrations/airflow/compare/README.md`. Run once, on 2026-12-24: by the rule set
  before the run, OpenLineage with a few lines of the author's code does better as a whole (15 of 19
  cases, none wrong, about a seventh of the time per task). NovaFabric answered 15 with one wrong
  beside Airflow, and 12 alone. Only NovaFabric could tell that a record was changed later, and it
  missed two swapped tries. Its completeness gate should notice those now; the comparison has not been run again.
