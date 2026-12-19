---
section: Changed
---

- **A policy denial of an evidence cart export now answers with a rule id and a fixed sentence**
  (`policy.denied`, `policy.engine_missing`, `policy.engine_error`, `policy.timeout`,
  `policy.not_boolean`) instead of the decision's own text. That text, including a reason written by
  your Rego, is in the audit log and the server log.
