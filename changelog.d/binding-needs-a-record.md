---
section: Fixed
---

- **A criterion binding cites a record file only when it holds a record the audit counts.** `nova evidence bind`
  cited a stream because the file existed, so a control could read `satisfied` on an empty or unreadable
  `model-calls.jsonl`, which capture creates empty for every run, while `nova audit` counted it as absent. A
  policy-events requirement now needs a policy or deny record, as in the audit.
