---
section: Added
---

- **The trace-to-fix example writes a handoff for a reviewer** (experimental).
  [`handoff.py`](examples/mlflow-trace-to-fix/handoff.py) puts the trace, the capsules and their
  digests, the code digests and the check results into `handoff.json` and a draft pull request text,
  and `--verify` says which of them no longer match the files. Nothing is sent or opened.
